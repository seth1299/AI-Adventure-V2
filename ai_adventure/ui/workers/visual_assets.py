from __future__ import annotations

from dataclasses import replace
from tempfile import NamedTemporaryFile
from uuid import uuid4

from PySide6.QtCore import QRunnable, QThreadPool

from ai_adventure.app.features import is_ai_enabled
from ai_adventure.bundled_images import adventure_image_genre
from ai_adventure.image_library import find_image_library_matches, has_image_catalog, save_image_library_copy
from ai_adventure.template_images import normalize_template_images, template_image_bytes

from ai_adventure.ui.common import *  # noqa: F401,F403
from ai_adventure.ui.workers.gemini import GeminiVisualAssetWorker as _GeminiVisualAssetWorker


class _ImageReuseSignals(QObject):
    completed = Signal(str, object)


class _ImageReuseWorker(QRunnable):
    def __init__(self, token, images_dir, genre, save_key, requests, api_key):
        super().__init__()
        self.signals = _ImageReuseSignals()
        self.token = token
        self.arguments = (images_dir, genre, save_key, requests)
        self.api_key = api_key

    def run(self) -> None:
        matches = {}
        try:
            matches = find_image_library_matches(*self.arguments, api_key=self.api_key)
        except Exception:
            LOGGER.exception("Could not search the shared image library.")
        self.signals.completed.emit(self.token, matches)


class _VisualAssetCoordinator(QObject):
    """Queues reusable image assets one at a time and applies results on the GUI thread."""

    assets_changed = Signal()
    initial_batch_finished = Signal(object)
    asset_status_changed = Signal(str, str, str)
    generation_failed = Signal(object, object, str)

    def __init__(
        self,
        *,
        images_dir: Path,
        api_key_path: Path,
        enabled: bool,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.images_dir = images_dir.expanduser().resolve()
        self.api_key_path = api_key_path.expanduser().resolve()
        self.enabled = bool(enabled)
        self._queue: list[tuple[SaveRepository, VisualAssetRequest, str, int]] = []
        self._queued_requests: set[tuple[str, str]] = set()
        self._automatic_reuse: set[tuple[str, str]] = set()
        self._checking_reuse: tuple[str, str] | None = None
        self._reuse_workers: dict[str, tuple[_ImageReuseWorker, Callable]] = {}
        self._thread: QThread | None = None
        self._worker: QObject | None = None
        self._active_subject: tuple[str, str, str] | None = None
        self._initial_batch_repositories: set[str] = set()
        self._source_selection_repositories: set[str] = set()
        self._initial_batch_repository_objects: dict[str, SaveRepository] = {}
        LOGGER.info(
            "Visual asset coordinator initialized: enabled=%s, images_dir=%s, "
            "api_key_path=%s.",
            self.enabled,
            self.images_dir,
            self.api_key_path,
        )
        if self.enabled:
            self.images_dir.mkdir(parents=True, exist_ok=True)

    def begin_initial_batch(self, repository: SaveRepository) -> None:
        """Queues the first finalized visual assets for this save."""

        self._initial_batch_repositories.add(str(repository.db_path))
        self._initial_batch_repository_objects[str(repository.db_path)] = repository
        self.scan(repository)
        self._finish_initial_batch_if_ready(repository)

    def prepare_initial_batch(
        self, repository: SaveRepository
    ) -> list[VisualAssetRequest]:
        """Registers initial assets without starting any paid image requests."""

        if not self.enabled:
            return []

        repository_key = str(repository.db_path)
        self._source_selection_repositories.add(repository_key)
        self._initial_batch_repositories.add(repository_key)
        self._initial_batch_repository_objects[repository_key] = repository
        model = normalize_image_model(
            repository.get_setting("images.model", DEFAULT_IMAGE_MODEL)
        )
        include_portrait = False
        if not str(repository.get_setting("player.appearance", "") or "").strip():
            setup = repository.get_setting("new_game.setup", {})
            images = normalize_template_images(setup.get("template_images")) if isinstance(setup, dict) else []
            name = str(repository.get_setting("player_name", "") or "").strip().casefold()
            include_portrait = any(
                image["subject_type"] == "player" and image["display_name"].casefold() == name for image in images
            )
        pending: list[VisualAssetRequest] = []
        for request in AssetGenerationService.requests_for(repository, include_player_without_appearance=include_portrait):
            target_path = AssetGenerationService.target_path(
                repository, request, self.images_dir
            )
            try:
                repository.ensure_visual_asset(
                    asset_id=request.asset_id,
                    subject_type=request.subject_type,
                    subject_key=request.subject_key,
                    display_name=request.display_name,
                    descriptor_hash=request.descriptor_hash,
                    filename=save_relative_image_filename(repository, request),
                    prompt=request.prompt,
                    model=model,
                    image_style=request.image_style,
                    visual_description=request.description,
                    basic_name=request.basic_name,
                    resolution_tier=request.image_size,
                    message_ids=request.message_ids,
                    ready=target_path.is_file(),
                )
            except ValueError as error:
                LOGGER.warning(
                    "Skipping invalid initial visual asset request %s: %s",
                    request.asset_id,
                    error,
                )
                continue
            if not target_path.is_file():
                # A missing image is a choice, not permission to bill the API.
                repository.set_visual_asset_status(request.asset_id, "skipped")
                pending.append(request)
        return pending

    def finish_initial_batch(self, repository: SaveRepository) -> None:
        """Ends source-selection mode after every initial asset has a disposition."""

        repository_key = str(repository.db_path)
        self._source_selection_repositories.discard(repository_key)
        self._initial_batch_repositories.discard(repository_key)
        self._initial_batch_repository_objects.pop(repository_key, None)

    def restore_initial_template_images(self, repository, requests, images):
        """Restore matching uploads before asking for the remaining image sources."""
        remaining = []
        for request in requests:
            data = template_image_bytes(images, request)
            if data is None:
                remaining.append(request)
                continue
            try:
                target = AssetGenerationService.target_path(repository, request, self.images_dir)
                width, height = save_scaled_png(data, target, max_pixels=request.maximum_pixels,
                                                allow_upscale=False)
                repository.set_visual_asset_status(request.asset_id, "ready", width=width, height=height)
                self.asset_status_changed.emit(request.asset_id, "ready", "")
            except Exception:
                LOGGER.exception("Could not restore template image for %s.", request.display_name)
                remaining.append(request)
        if len(remaining) != len(requests):
            self.assets_changed.emit()
        return remaining

    def reuse_initial_images(
        self, repository: SaveRepository, requests: list[VisualAssetRequest], *,
        on_complete: Callable[[], None] | None = None,
    ) -> bool:
        """Fill missing previews from compatible assets before source selection."""
        genre = adventure_image_genre(repository.get_setting)
        candidates = [
            request for request in requests
            if has_image_catalog(self.images_dir, genre, request)
            and not (repository.get_visual_asset(request.subject_type, request.subject_key) or {}).get("default_image")
        ]
        if not candidates:
            return False

        def apply_matches(matches: dict) -> None:
            try:
                if str(repository.db_path) in self._source_selection_repositories:
                    for request in candidates:
                        if match := matches.get(request.asset_id):
                            self._reuse_image(repository, request, match)
            finally:
                if on_complete is not None:
                    on_complete()

        if on_complete is None:
            apply_matches(find_image_library_matches(
                self.images_dir, genre, str(repository.db_path.resolve()), candidates,
            ))
            return False
        self._check_library(repository, genre, candidates, apply_matches)
        return True

    @staticmethod
    def _request_key(repository: SaveRepository, request: VisualAssetRequest) -> tuple[str, str]:
        return str(repository.db_path), request.asset_id

    def _check_library(self, repository, genre, requests, callback) -> None:
        token = uuid4().hex
        api_key = ""
        if is_ai_enabled() and _bool_setting(repository.get_setting("images.enabled", True), True):
            api_key = read_api_key(self.api_key_path)
        worker = _ImageReuseWorker(
            token, self.images_dir, genre, str(repository.db_path.resolve()), requests, api_key,
        )
        worker.signals.completed.connect(self._library_checked, Qt.ConnectionType.QueuedConnection)
        self._reuse_workers[token] = worker, callback
        try:
            QThreadPool.globalInstance().start(worker)
        except Exception:
            self._reuse_workers.pop(token, None)
            raise

    @Slot(str, object)
    def _library_checked(self, token: str, matches: dict) -> None:
        entry = self._reuse_workers.pop(token, None)
        if entry is not None:
            entry[1](matches)

    def _reuse_image(self, repository: SaveRepository, request: VisualAssetRequest, reusable: dict) -> bool:
        target_path = AssetGenerationService.target_path(repository, request, self.images_dir)
        temporary_path = None
        try:
            if target_path.is_file():
                return False
            target_path.parent.mkdir(parents=True, exist_ok=True)
            width, height = reusable["width"], reusable["height"]
            with NamedTemporaryFile(dir=target_path.parent, delete=False) as output:
                temporary_path = Path(output.name)
            if request.uses_transparent_background:
                # Older generated cutouts can carry residual matte even when
                # they already have alpha. Clean the new save's copy on reuse.
                data = reusable["source_path"].read_bytes()
                try:
                    width, height = save_scaled_png(
                        data, temporary_path, max_pixels=max(width, height),
                        allow_upscale=False, remove_icon_background=True,
                    )
                except ValueError:
                    temporary_path.write_bytes(data)
            else:
                shutil.copyfile(reusable["source_path"], temporary_path)
            temporary_path.replace(target_path)
            repository.set_visual_asset_status(request.asset_id, "ready", width=width, height=height)
            LOGGER.info("Reused visual asset %s (score %.1f).", request.filename, reusable["score"])
            return True
        except OSError as error:
            LOGGER.warning("Could not reuse visual asset for %s: %s", request.display_name, error)
            return False
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def upload_initial_image(
        self,
        repository: SaveRepository,
        request: VisualAssetRequest,
        source_path: Path,
    ) -> tuple[bool, str]:
        """Normalizes one player-selected image into the save image cache."""

        if not source_path.is_file():
            return False, "The selected file no longer exists."
        try:
            target_path = AssetGenerationService.target_path(
                repository, request, self.images_dir
            )
            width, height = save_scaled_png(
                source_path.read_bytes(),
                target_path,
                max_pixels=request.maximum_pixels,
                allow_upscale=False,
                detect_icon_background=request.uses_transparent_background,
            )
            repository.set_visual_asset_status(
                request.asset_id,
                "ready",
                width=width,
                height=height,
            )
        except Exception as error:
            LOGGER.warning("Could not store uploaded image %s: %s", source_path, error)
            repository.set_visual_asset_status(
                request.asset_id,
                "failed",
                error_message=str(error),
            )
            self.asset_status_changed.emit(request.asset_id, "failed", str(error))
            return False, f"Could not use that image: {error}"
        self.asset_status_changed.emit(request.asset_id, "ready", "")
        self.assets_changed.emit()
        self._automatic_reuse.discard(self._request_key(repository, request))
        return True, ""

    def reset_initial_upload(
        self, repository: SaveRepository, request: VisualAssetRequest,
    ) -> tuple[bool, str]:
        """Remove the save's staged cache copy and restore the undecided state."""
        target = AssetGenerationService.target_path(repository, request, self.images_dir)
        try:
            if not target.resolve().is_relative_to(self.images_dir.resolve()):
                raise ValueError("Image path is outside the adventure image cache.")
            with repository.transaction():
                self.skip_initial_image(repository, request)
                target.unlink(missing_ok=True)
        except Exception:
            LOGGER.exception("Could not reset the initial upload for %s.", request.display_name)
            return False, "Could not reset the uploaded image."
        self.assets_changed.emit()
        return True, ""

    def skip_initial_image(
        self, repository: SaveRepository, request: VisualAssetRequest
    ) -> None:
        """Persists an explicit no-image choice without making it a retryable failure."""

        repository.set_visual_asset_status(
            request.asset_id,
            "skipped",
            error_message="Skipped by player during new-game image selection.",
        )
        self._automatic_reuse.discard(self._request_key(repository, request))

    def create_initial_image(
        self, repository: SaveRepository, request: VisualAssetRequest
    ) -> tuple[bool, str]:
        """Queues one initial image only after the player requests generation."""

        if not self.enabled or not is_ai_enabled():
            return False, "Image generation is disabled for this build."
        if not _bool_setting(repository.get_setting("images.enabled", True), True):
            return False, "Gemini image generation is disabled for this adventure."
        if not read_api_key(self.api_key_path):
            return False, "A Google Gemini API key is required to create this image."
        model = normalize_image_model(
            repository.get_setting("images.model", DEFAULT_IMAGE_MODEL)
        )
        limit = _clamped_int(
            repository.get_setting("images.maximum_generated", DEFAULT_IMAGE_LIMIT),
            DEFAULT_IMAGE_LIMIT,
            1,
            10_000,
        )
        if repository.visual_asset_generation_count() >= limit:
            return False, "The image-generation limit for this save has been reached."
        queued_for_repository = sum(
            1
            for queued_repository, _queued_request, _queued_model, _queued_limit in self._queue
            if str(queued_repository.db_path) == str(repository.db_path)
        )
        if repository.visual_asset_generation_count() + queued_for_repository >= limit:
            return False, "The image-generation limit for this save has already been reserved."
        record = repository.get_visual_asset_by_id(request.asset_id)
        if record is None:
            return False, "The image asset is no longer available."
        if record.get("status") == "generating":
            return True, ""
        repository.set_visual_asset_status(request.asset_id, "queued")
        key = self._request_key(repository, request)
        self._automatic_reuse.discard(key)
        if key not in self._queued_requests:
            self._queue.append((repository, request, model, limit))
            self._queued_requests.add(key)
        self._start_next()
        return True, ""

    def _is_initial_batch(self, repository: SaveRepository) -> bool:
        """Returns whether per-image refreshes are currently suppressed for a save."""

        return str(repository.db_path) in self._initial_batch_repositories

    def _initial_batch_has_pending_work(self, repository: SaveRepository) -> bool:
        """Checks queued, active, and still-generatable visual assets for a save."""

        if self._checking_reuse is not None and self._checking_reuse[0] == str(repository.db_path):
            return True
        if not self.enabled or not _bool_setting(
            repository.get_setting("images.enabled", True),
            True,
        ) or not read_api_key(self.api_key_path):
            return False
        limit = _clamped_int(
            repository.get_setting("images.maximum_generated", DEFAULT_IMAGE_LIMIT),
            DEFAULT_IMAGE_LIMIT,
            1,
            10_000,
        )
        if repository.visual_asset_generation_count() >= limit:
            return False

        repository_key = str(repository.db_path)
        if any(
            str(queued_repository.db_path) == repository_key
            for queued_repository, _request, _model, _limit in self._queue
        ):
            return True
        if self._thread is not None:
            worker_request = getattr(self._worker, "_request", None)
            if isinstance(worker_request, VisualAssetRequest):
                current_record = repository.get_visual_asset_by_id(
                    worker_request.asset_id
                )
                if current_record is not None and current_record.get("status") == "generating":
                    return True
        return any(
            str(record.get("status", "")) in {"queued", "generating"}
            for record in (
                repository.get_visual_asset_by_id(request.asset_id)
                for request in build_visual_asset_requests(repository)
            )
            if record is not None
        )

    def _finish_initial_batch_if_ready(self, repository: SaveRepository) -> None:
        """Emits one completion signal after the initial visual queue is drained."""

        repository_key = str(repository.db_path)
        if (
            repository_key in self._initial_batch_repositories
            and self._thread is None
            and not self._initial_batch_has_pending_work(repository)
        ):
            self._initial_batch_repositories.discard(repository_key)
            self._initial_batch_repository_objects.pop(repository_key, None)
            self.initial_batch_finished.emit(repository)

    def scan(self, repository: SaveRepository | None) -> None:
        """Registers cache hits and queues missing current entity images."""

        if repository is None:
            return
        if (repository.get_setting("new_game.opening_pending", False)
                or str(repository.db_path) in self._source_selection_repositories):
            # Explicit initial choices own the queue; automatic scans must not
            # discover more work while the opening or source dialog is pending.
            return
        if not self.enabled:
            LOGGER.info(
                "Visual asset scan skipped: coordinator disabled for %s.",
                repository.db_path,
            )
            return
        images_enabled = _bool_setting(
            repository.get_setting("images.enabled", True), True
        )
        has_api_key = is_ai_enabled() and bool(read_api_key(self.api_key_path))
        genre = adventure_image_genre(repository.get_setting)
        model = normalize_image_model(
            repository.get_setting("images.model", DEFAULT_IMAGE_MODEL)
        )
        limit = _clamped_int(
            repository.get_setting("images.maximum_generated", DEFAULT_IMAGE_LIMIT),
            DEFAULT_IMAGE_LIMIT,
            1,
            10_000,
        )
        requests = AssetGenerationService.requests_for(repository)
        queued_count = 0
        ready_count = 0
        skipped_record_count = 0
        skipped_key_count = 0
        for request in requests:
            if request.subject_type in {"inventory", "skill", "location"}:
                asset = repository.get_visual_asset(request.subject_type, request.subject_key) or {}
                if asset.get("default_image"):
                    ready_count += 1
                    continue
            if request.subject_type == "player":
                # Adding profile traits must not queue a paid replacement for an
                # existing portrait of the same appearance and art style.
                appearance = str(repository.get_setting("player.appearance", "") or "").strip()
                previous_id = replace(request, description=appearance).asset_id
                if previous_id != request.asset_id:
                    existing = repository.get_visual_asset_by_id(previous_id)
                    if (existing and existing.get("status") == "ready"
                            and (self.images_dir / existing["filename"]).is_file()
                            and repository.get_visual_asset_by_id(request.asset_id) is None):
                        repository.link_visual_asset_messages(previous_id, request.message_ids)
                        ready_count += 1
                        continue
            if request.subject_type == "npc":
                existing = repository.get_visual_asset("npc", request.subject_key)
                requested = repository.get_visual_asset_by_id(request.asset_id)
                explicit_retry = bool(requested and requested.get("status") == "queued"
                                      and requested.get("generation_requested", 0) > 0)
                if existing and (self.images_dir / existing["filename"]).is_file() and not explicit_retry:
                    repository.link_visual_asset_messages(existing["asset_id"], request.message_ids)
                    ready_count += 1
                    continue
                subject = (str(repository.db_path), request.subject_type, request.subject_key)
                if self._active_subject == subject or any(
                    (str(queued_repository.db_path), queued_request.subject_type, queued_request.subject_key) == subject
                    for queued_repository, queued_request, _model, _limit in self._queue
                ):
                    skipped_record_count += 1
                    continue
            relative_filename = save_relative_image_filename(repository, request)
            target_path = AssetGenerationService.target_path(
                repository, request, self.images_dir
            )
            try:
                record = repository.ensure_visual_asset(
                    asset_id=request.asset_id,
                    subject_type=request.subject_type,
                    subject_key=request.subject_key,
                    display_name=request.display_name,
                    descriptor_hash=request.descriptor_hash,
                    filename=relative_filename,
                    prompt=request.prompt,
                    model=model,
                    image_style=request.image_style,
                    visual_description=request.description,
                    basic_name=request.basic_name,
                    resolution_tier=request.image_size,
                    message_ids=request.message_ids,
                    ready=target_path.is_file(),
                )
            except ValueError as error:
                # A newly added entity type should not prevent the rest of a
                # save's visual batch from completing.  The repository owns
                # the canonical allowlist; this guard keeps an invalid or
                # future request from stranding the initial-generation modal.
                LOGGER.warning(
                    "Skipping invalid visual asset request: subject=%s/%s "
                    "asset_id=%s error=%s.",
                    request.subject_type,
                    request.display_name,
                    request.asset_id,
                    error,
                )
                continue
            if target_path.is_file():
                ready_count += 1
                continue
            if record.get("status") != "queued":
                skipped_record_count += 1
                LOGGER.debug(
                    "Visual asset not queued: subject=%s/%s status=%s.",
                    request.subject_type,
                    request.display_name,
                    record.get("status"),
                )
                continue
            key = self._request_key(repository, request)
            if key in self._queued_requests:
                continue
            if (not images_enabled or not has_api_key) and not has_image_catalog(self.images_dir, genre, request):
                skipped_key_count += 1
                continue
            self._queue.append((repository, request, model, limit))
            self._queued_requests.add(key)
            self._automatic_reuse.add(key)
            queued_count += 1
        LOGGER.info(
            "Visual asset scan summary: save=%s enabled=%s api_key=%s model=%s "
            "limit=%s generated=%s discovered=%s ready=%s queued=%s "
            "skipped_record=%s skipped_missing_key=%s queue_total=%s.",
            repository.db_path,
            images_enabled,
            has_api_key,
            model,
            limit,
            repository.visual_asset_generation_count(),
            len(requests),
            ready_count,
            queued_count,
            skipped_record_count,
            skipped_key_count,
            len(self._queue),
        )
        self._start_next()
        self._finish_initial_batch_if_ready(repository)

    def _start_next(self) -> None:
        """Starts the next affordable queued request."""

        if self._thread is not None or self._checking_reuse is not None:
            return
        while self._queue:
            repository, request, model, limit = self._queue.pop(0)
            key = self._request_key(repository, request)
            record = repository.get_visual_asset_by_id(request.asset_id)
            if record is None or record.get("status") != "queued":
                self._queued_requests.discard(key)
                self._automatic_reuse.discard(key)
                continue
            if key in self._automatic_reuse:
                genre = adventure_image_genre(repository.get_setting)
                if has_image_catalog(self.images_dir, genre, request):
                    self._start_automatic_reuse(repository, request, model, limit, genre)
                    return
            self._queued_requests.discard(key)
            self._automatic_reuse.discard(key)
            if not _bool_setting(
                repository.get_setting("images.enabled", True),
                True,
            ) or not is_ai_enabled() or not read_api_key(self.api_key_path):
                continue
            if repository.visual_asset_generation_count() >= limit:
                LOGGER.info(
                    "Visual asset generation limit reached for %s; leaving %s queued.",
                    repository.db_path,
                    request.asset_id,
                )
                continue

            repository.set_visual_asset_status(request.asset_id, "generating")
            thread = QThread(self)
            worker = _GeminiVisualAssetWorker(
                request,
                api_key_path=self.api_key_path,
                model=model,
            )
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.completed.connect(
                lambda completed_request, image_bytes, mime_type,
                repository=repository: self._handle_completed(
                    repository,
                    completed_request,
                    image_bytes,
                    mime_type,
                )
            )
            worker.failed.connect(
                lambda failed_request, message,
                repository=repository: self._handle_failed(
                    repository,
                    failed_request,
                    message,
                )
            )
            worker.finished.connect(thread.quit)
            worker.finished.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            # Use the coordinator's bound slot directly.  A lambda here can be
            # lost during Qt thread teardown, leaving the coordinator holding a
            # completed thread and preventing the next visual request from starting.
            thread.finished.connect(self._clear_worker)
            self._thread = thread
            self._worker = worker
            self._active_subject = (str(repository.db_path), request.subject_type, request.subject_key)
            thread.start()
            return

    def _start_automatic_reuse(self, repository, request, model, limit, genre) -> None:
        key = self._request_key(repository, request)
        self._checking_reuse = key
        self._active_subject = (key[0], request.subject_type, request.subject_key)

        def complete(matches: dict) -> None:
            will_generate = False
            try:
                still_automatic = key in self._automatic_reuse
                record = repository.get_visual_asset_by_id(request.asset_id)
                if record is None or record.get("status") != "queued":
                    return
                match = matches.get(request.asset_id) if still_automatic else None
                if match and self._reuse_image(repository, request, match):
                    if not self._is_initial_batch(repository):
                        self.assets_changed.emit()
                    return
                self._queue.insert(0, (repository, request, model, limit))
                will_generate = True
            finally:
                self._automatic_reuse.discard(key)
                if not will_generate:
                    self._queued_requests.discard(key)
                self._checking_reuse = None
                self._active_subject = None
                self._start_next()
                self._finish_initial_batch_if_ready(repository)

        try:
            self._check_library(repository, genre, [request], complete)
        except Exception:
            LOGGER.exception("Could not start the shared image check.")
            complete({})

    def _handle_completed(
        self,
        repository: SaveRepository,
        request: VisualAssetRequest,
        image_bytes: bytes,
        _mime_type: str,
    ) -> None:
        """Normalizes and records one completed generated image."""

        target_path = AssetGenerationService.target_path(repository, request, self.images_dir)
        try:
            width, height = save_scaled_png(
                image_bytes,
                target_path,
                max_pixels=request.maximum_pixels,
                remove_icon_background=request.uses_transparent_background,
            )
        except Exception as error:
            LOGGER.warning("Failed to save generated image %s: %s", request.filename, error)
            self._handle_failed(repository, request, str(error))
            return
        try:
            save_image_library_copy(
                self.images_dir, target_path, request,
                genre=adventure_image_genre(repository.get_setting),
                save_key=str(repository.db_path.resolve()),
            )
        except (OSError, ValueError) as error:
            LOGGER.warning("Could not publish generated image %s in the shared library: %s",
                           request.filename, error)
        repository.set_visual_asset_status(
            request.asset_id,
            "ready",
            width=width,
            height=height,
        )
        self.asset_status_changed.emit(request.asset_id, "ready", "")
        record = repository.get_visual_asset_by_id(request.asset_id)
        LOGGER.info(
            "Generated visual asset %s (%sx%s) using %s.",
            request.filename,
            width,
            height,
            record.get("model", "") if record else DEFAULT_IMAGE_MODEL,
        )
        if not self._is_initial_batch(repository):
            self.assets_changed.emit()

    def _handle_failed(
        self,
        repository: SaveRepository,
        request: VisualAssetRequest,
        message: str,
    ) -> None:
        """Records one clean failure without automatic paid retries."""

        repository.set_visual_asset_status(
            request.asset_id,
            "failed",
            error_message=message,
        )
        self.asset_status_changed.emit(request.asset_id, "failed", message)
        self.generation_failed.emit(repository, request, message)
        if not self._is_initial_batch(repository):
            self.assets_changed.emit()

    @Slot()
    def _clear_worker(
        self,
        thread: QThread | None = None,
        worker: QObject | None = None,
    ) -> None:
        """Releases one worker and continues the serial queue."""

        if thread is None or self._thread is thread:
            self._thread = None
        if worker is None or self._worker is worker:
            self._worker = None
            self._active_subject = None
        LOGGER.debug(
            "Visual asset worker finished; %s request(s) remain queued.",
            len(self._queue),
        )
        self._start_next()
        if self._thread is None:
            for repository in tuple(self._initial_batch_repository_objects.values()):
                # Reconcile durable queued records in case a previous worker
                # exited before its in-memory queue entry was advanced.
                self.scan(repository)
                self._finish_initial_batch_if_ready(repository)
