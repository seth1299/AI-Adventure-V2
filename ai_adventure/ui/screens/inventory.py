from __future__ import annotations

from ai_adventure.ui.common import *  # noqa: F401,F403
from ai_adventure.ui.dialogues import *  # noqa: F401,F403
from PySide6.QtWidgets import QGraphicsOpacityEffect
from ai_adventure.inventory_sorting import inventory_row_weight
from ai_adventure.inventory_storage import inventory_access, inventory_item_base_name, is_container, is_vehicle, move_error, metadata as storage_metadata


class InventoryMoveDialog(QDialog):
    """Choose among destinations the player can physically reach right now."""

    def __init__(self, destinations: list[tuple[str, str]], *, parent: QWidget | None = None,
                 item_count: int = 1, quantity_limits: dict[str, int] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Move Item" if item_count == 1 else f"Move {item_count} Selected Items")
        self.destination_combo = QComboBox()
        self.destination_combo.setObjectName("inventoryMoveDestination")
        for label, item_id in destinations:
            self.destination_combo.addItem(label, item_id)
        form = QFormLayout()
        form.addRow("Move to where?", self.destination_combo)
        self.quantity_input: QSpinBox | None = None
        if quantity_limits:
            self.quantity_input = QSpinBox()
            self.quantity_input.setObjectName("inventoryMoveQuantity")
            self.quantity_slider = QSlider(Qt.Orientation.Horizontal)
            self.quantity_slider.setObjectName("inventoryMoveQuantitySlider")
            self.quantity_slider.setAccessibleName("Quantity to move")
            self.quantity_input.setAccessibleName("Quantity to move")
            self.quantity_slider.valueChanged.connect(self.quantity_input.setValue)
            self.quantity_input.valueChanged.connect(self.quantity_slider.setValue)
            quantity_row = QHBoxLayout()
            quantity_row.addWidget(self.quantity_slider, 1)
            quantity_row.addWidget(self.quantity_input)
            form.addRow("Quantity:", quantity_row)

            def update_quantity_range() -> None:
                limit = min(quantity_limits[self.destination_combo.currentData()], 2_147_483_647)
                self.quantity_slider.setRange(1, limit)
                self.quantity_input.setRange(1, limit)

            update_quantity_range()
            self.quantity_input.setValue(self.quantity_input.maximum())
            self.destination_combo.currentIndexChanged.connect(update_quantity_range)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Move")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout()
        if item_count > 1:
            summary = QLabel("Move whole stacks together. Contents stay inside selected containers.")
            summary.setWordWrap(True)
            layout.addWidget(summary)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.setLayout(layout)
        self.setMinimumWidth(320)

    def move_quantity(self) -> int | None:
        return self.quantity_input.value() if self.quantity_input is not None else None


class InventoryLocationPanel(QGroupBox):
    """Compact list of inventory items stored at one free-text location."""

    SORT_OPTIONS = (
        ("Name", "name"),
        ("Category", "category"),
        ("Price", "price"),
        ("Quantity", "quantity"),
        ("Weight", "weight"),
    )

    def __init__(
        self,
        location: str,
        items: list[dict[str, Any]],
        on_item_clicked: Callable[[dict[str, Any]], None],
        *,
        sort_field: str = "name",
        sort_descending: bool = False,
        secondary_sort_field: str = "",
        secondary_sort_descending: bool = False,
        on_sort_changed: Callable[[str, bool, str, bool], None] | None = None,
        denominations: list[dict[str, Any]] | None = None,
        selected_item_ids: set[str] | None = None,
        on_selection_changed: Callable[[str, bool], None] | None = None,
    ) -> None:
        super().__init__(f"{_inventory_location_label(location)} ({len(items)})")
        self.location = location
        self._items = [dict(item) for item in items]
        self._on_item_clicked = on_item_clicked
        self._on_sort_changed = on_sort_changed
        self._denominations = denominations
        self._selected_item_ids = selected_item_ids if selected_item_ids is not None else set()
        self._on_selection_changed = on_selection_changed
        self.item_checkboxes: dict[str, QCheckBox] = {}
        self._secondary_sort_field_preference = str(secondary_sort_field or "")
        self.item_buttons: list[QPushButton] = []
        self.group_separators: list[QFrame] = []
        layout = QVBoxLayout()

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Sort by:"))
        self.sort_field_combo = QComboBox()
        self.sort_field_combo.setObjectName("inventoryLocationSortField")
        for label, value in self.SORT_OPTIONS:
            self.sort_field_combo.addItem(label, value)
        _set_combo_to_data(self.sort_field_combo, sort_field)
        controls.addWidget(self.sort_field_combo, 1)

        self.sort_direction_combo = QComboBox()
        self.sort_direction_combo.setObjectName("inventoryLocationSortDirection")
        self.sort_direction_combo.addItem("Ascending", False)
        self.sort_direction_combo.addItem("Descending", True)
        direction_index = self.sort_direction_combo.findData(bool(sort_descending))
        self.sort_direction_combo.setCurrentIndex(max(0, direction_index))
        controls.addWidget(self.sort_direction_combo)
        layout.addLayout(controls)

        secondary_controls = QHBoxLayout()
        secondary_controls.addWidget(QLabel("Then by:"))
        self.secondary_sort_field_combo = QComboBox()
        self.secondary_sort_field_combo.setObjectName(
            "inventoryLocationSecondarySortField"
        )
        self.secondary_sort_field_combo.addItem("None", "")
        for label, value in self.SORT_OPTIONS:
            self.secondary_sort_field_combo.addItem(label, value)
        _set_combo_to_data(self.secondary_sort_field_combo, secondary_sort_field)
        secondary_controls.addWidget(self.secondary_sort_field_combo, 1)

        self.secondary_sort_direction_combo = QComboBox()
        self.secondary_sort_direction_combo.setObjectName(
            "inventoryLocationSecondarySortDirection"
        )
        self.secondary_sort_direction_combo.addItem("Ascending", False)
        self.secondary_sort_direction_combo.addItem("Descending", True)
        secondary_direction_index = self.secondary_sort_direction_combo.findData(
            bool(secondary_sort_descending)
        )
        self.secondary_sort_direction_combo.setCurrentIndex(
            max(0, secondary_direction_index)
        )
        secondary_controls.addWidget(self.secondary_sort_direction_combo)
        layout.addLayout(secondary_controls)

        self.select_all_button = QPushButton("Select all")
        self.select_all_button.setToolTip("Select all movable, accessible stacks in this location")
        self.select_all_button.clicked.connect(self._select_all_items)
        selection_controls = QHBoxLayout()
        selection_controls.addWidget(self.select_all_button)
        selection_controls.addStretch()
        layout.addLayout(selection_controls)

        self.item_list_layout = QVBoxLayout()
        layout.addLayout(self.item_list_layout)
        layout.addStretch(1)
        self.setLayout(layout)

        self.sort_field_combo.currentIndexChanged.connect(self._sorting_changed)
        self.sort_direction_combo.currentIndexChanged.connect(self._sorting_changed)
        self.secondary_sort_field_combo.currentIndexChanged.connect(
            self._sorting_changed
        )
        self.secondary_sort_direction_combo.currentIndexChanged.connect(
            self._sorting_changed
        )
        self._sync_secondary_sort_controls()
        self._render_items()

    def _sorting_changed(self, _index: int) -> None:
        """Applies this location's independent sort selection immediately."""

        if self.sender() is self.secondary_sort_field_combo:
            self._secondary_sort_field_preference = str(
                self.secondary_sort_field_combo.currentData() or ""
            )
        sort_field = str(self.sort_field_combo.currentData() or "name")
        sort_descending = bool(self.sort_direction_combo.currentData())
        secondary_sort_field = str(
            self.secondary_sort_field_combo.currentData() or ""
        )
        secondary_sort_descending = bool(
            self.secondary_sort_direction_combo.currentData()
        )
        self._sync_secondary_sort_controls()
        if self._on_sort_changed is not None:
            self._on_sort_changed(
                sort_field,
                sort_descending,
                secondary_sort_field,
                secondary_sort_descending,
            )
        self._render_items()

    def _sync_secondary_sort_controls(self) -> None:
        """Keeps secondary choices distinct from the primary sort field."""

        primary_sort_field = str(self.sort_field_combo.currentData() or "name")
        current_secondary = self._secondary_sort_field_preference
        if current_secondary == primary_sort_field:
            current_secondary = ""

        self.secondary_sort_field_combo.blockSignals(True)
        self.secondary_sort_field_combo.clear()
        self.secondary_sort_field_combo.addItem("None", "")
        for label, value in self.SORT_OPTIONS:
            if value != primary_sort_field:
                self.secondary_sort_field_combo.addItem(label, value)
        _set_combo_to_data(self.secondary_sort_field_combo, current_secondary)
        self.secondary_sort_field_combo.blockSignals(False)

        has_secondary_sort = bool(self.secondary_sort_field_combo.currentData())
        self.secondary_sort_direction_combo.setEnabled(has_secondary_sort)

    def _render_items(self) -> None:
        """Rebuilds the item buttons in the selected order."""

        while self.item_list_layout.count():
            layout_item = self.item_list_layout.takeAt(0)
            if layout_item is None:
                continue
            widget = layout_item.widget()
            if widget is not None:
                widget.deleteLater()

        self.item_buttons.clear()
        self.item_checkboxes.clear()
        self.group_separators.clear()
        sort_field = str(self.sort_field_combo.currentData() or "name")
        sort_descending = bool(self.sort_direction_combo.currentData())
        secondary_sort_field = str(
            self.secondary_sort_field_combo.currentData() or ""
        )
        secondary_sort_descending = bool(
            self.secondary_sort_direction_combo.currentData()
        )
        sorted_items = sort_inventory_items(
            self._items,
            primary_field=sort_field,
            primary_descending=sort_descending,
            secondary_field=secondary_sort_field,
            secondary_descending=secondary_sort_descending,
        )
        previous_group: Any = None
        for index, item in enumerate(sorted_items):
            group = self._item_group_key(item, sort_field)
            if index > 0 and group != previous_group:
                separator = QFrame()
                separator.setObjectName("inventorySortGroupSeparator")
                separator.setFrameShape(QFrame.Shape.HLine)
                separator.setFrameShadow(QFrame.Shadow.Sunken)
                separator.setToolTip("New sort group")
                self.item_list_layout.addWidget(separator)
                self.group_separators.append(separator)
            previous_group = group

            quantity = max(0, _safe_int(item.get("quantity", 0), 0))
            unit = str(item.get("quantity_unit", "each") or "each")
            category = str(item.get("category", "Item") or "Item")
            base_name = inventory_item_base_name(item)
            display_name = _inventory_item_display_name(
                base_name,
                quantity,
                unit,
            )
            display_quantity = _inventory_quantity_display(quantity, unit)
            if quantity != 1:
                display_name = f"{display_name} ({display_quantity})"
            value = format_currency_amount(
                max(0, _safe_int(item.get("value_base_units", 0), 0)),
                self._denominations,
            )
            total_weight = inventory_row_weight(item)
            weight = ("Weight unknown" if total_weight is None else
                      f"{total_weight:g} lb" + (" total" if quantity != 1 else ""))
            details = [value, category, weight]
            button = QPushButton(f"{display_name}\n{'  ·  '.join(details)}")
            button.setObjectName("inventoryItemButton")
            button.setMinimumHeight(52)
            button.setToolTip("Open all item details")
            if item.get("available") is False:
                opacity = QGraphicsOpacityEffect(button)
                opacity.setOpacity(0.45)
                button.setGraphicsEffect(opacity)
                button.setToolTip(str(item.get("access_reason") or "Item is not currently accessible.") + " Click to view details.")
            button.clicked.connect(
                lambda _checked=False, selected=dict(item): self._on_item_clicked(selected)
            )
            row = QWidget()
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            item_id = str(item.get("id", ""))
            checkbox = QCheckBox()
            checkbox.setObjectName("inventoryItemSelection")
            checkbox.setAccessibleName(f"Select {base_name or 'item'} for moving")
            selectable = bool(item_id) and item.get("available") is not False and storage_metadata(item).get("moveable", True) is True
            checkbox.setEnabled(selectable)
            checkbox.setChecked(item_id in self._selected_item_ids)
            checkbox.setToolTip("Select this whole stack to move" if selectable else
                                str(item.get("access_reason") or "Item cannot be moved/stored."))
            checkbox.toggled.connect(lambda checked, item_id=item_id: self._select_item(item_id, checked))
            row_layout.addWidget(checkbox)
            row_layout.addWidget(button, 1)
            self.item_list_layout.addWidget(row)
            self.item_checkboxes[item_id] = checkbox
            self.item_buttons.append(button)
        self.select_all_button.setEnabled(any(checkbox.isEnabled() for checkbox in self.item_checkboxes.values()))

    def _select_all_items(self) -> None:
        for checkbox in self.item_checkboxes.values():
            if checkbox.isEnabled():
                checkbox.setChecked(True)

    def _select_item(self, item_id: str, checked: bool) -> None:
        if checked:
            self._selected_item_ids.add(item_id)
        else:
            self._selected_item_ids.discard(item_id)
        if self._on_selection_changed is not None:
            self._on_selection_changed(item_id, checked)

    @staticmethod
    def _item_group_key(item: dict[str, Any], sort_field: str) -> Any:
        """Returns the dynamic group represented by the active sort option."""

        if sort_field == "category":
            return str(item.get("category", "Item") or "Item").casefold()
        if sort_field == "price":
            return max(0, _safe_int(item.get("value_base_units", 0), 0))
        if sort_field == "quantity":
            return max(0, _safe_int(item.get("quantity", 0), 0))
        if sort_field == "weight":
            return inventory_row_weight(item)
        name = inventory_item_base_name(item).strip().casefold()
        return name[:1] or "#"


class InventoryScreen(RepositoryBackedWidget):
    """Location-grouped inventory journal with modeless item details."""

    def __init__(self, *, playtesting_tools: bool = False) -> None:
        super().__init__()

        self.playtesting_tools = bool(playtesting_tools)
        self._selected_item_name = ""
        self._move_selection: set[str] = set()
        self._selection_repository = None
        self._loading_item_editor = False
        self._inventory_items: dict[str, dict[str, Any]] = {}
        self._catalog_by_name: dict[str, dict[str, Any]] = {}
        self._denominations: list[dict[str, Any]] = []
        self._item_detail_dialogs: dict[str, InventoryItemDetailsDialog] = {}
        self._location_sort_settings: dict[
            str,
            tuple[str, bool, str, bool],
        ] = {}
        self.location_panels: list[InventoryLocationPanel] = []
        self.currency_label = QLabel("Currency: 0")
        self.equipment_combos: dict[str, QComboBox] = {}
        self._changing_equipment = False
        self._equipment_selection: dict[str, str] = {}
        self.equipment_group = self._build_equipment_group()
        self.equipment_group.setEnabled(False)
        self.carrying_label = QLabel()
        self.carrying_label.setWordWrap(True)
        self.move_selected_button = QPushButton("Move selected…")
        self.move_selected_button.setObjectName("inventoryMoveSelected")
        self.move_selected_button.clicked.connect(self._move_selected_items)
        self.clear_selection_button = QPushButton("Clear selection")
        self.clear_selection_button.clicked.connect(self._clear_move_selection)
        self.selection_label = QLabel("0 selected")
        self._update_move_selection()

        self.inventory_scroll = QScrollArea()
        self.inventory_scroll.setWidgetResizable(True)
        self.inventory_scroll.setObjectName("inventoryLocationScroll")
        self.inventory_panel_host = QWidget()
        self.inventory_panel_layout = QGridLayout()
        self.inventory_panel_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.inventory_panel_layout.setHorizontalSpacing(14)
        self.inventory_panel_layout.setVerticalSpacing(14)
        self.inventory_panel_host.setLayout(self.inventory_panel_layout)
        self.inventory_scroll.setWidget(self.inventory_panel_host)

        layout = QVBoxLayout()
        header = QHBoxLayout()
        summary = QVBoxLayout()
        summary.addWidget(QLabel("Inventory"))
        summary.addWidget(self.currency_label)
        summary.addWidget(self.carrying_label)
        summary.addWidget(_button_row(self.move_selected_button, self.clear_selection_button, self.selection_label))
        summary.addStretch()
        header.addLayout(summary, 1)
        header.addWidget(self.equipment_group, 1, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        layout.addWidget(self.inventory_scroll, 1)

        if self.playtesting_tools:
            layout.addWidget(self._build_playtesting_item_editor())

        self.setLayout(layout)

    def _build_equipment_group(self) -> QGroupBox:
        group = QGroupBox("Equipped Items")
        group.setMaximumWidth(640)
        grid = QGridLayout(group)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        tooltips = {
            "Main Hand": "Hold a weapon or a portable container.",
            "Off Hand": "Hold a one-handed weapon, a shield, or a portable container.",
            "Back": "Wear a backpack or other back-worn container.",
            "Belt": "Wear a tool belt or attach gear with a belt clip, clasp, or carabiner.",
        }
        rows_per_column = (len(EQUIPMENT_SLOTS) + 1) // 2
        for index, slot in enumerate(EQUIPMENT_SLOTS):
            column, row = divmod(index, rows_per_column)
            combo = QComboBox()
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(9)
            combo.setAccessibleName(slot)
            combo.setAccessibleDescription(tooltips.get(slot, "Equipping armor fills every slot it covers."))
            combo.currentIndexChanged.connect(lambda _index, slot=slot: self._equipment_changed(slot))
            self.equipment_combos[slot] = combo
            label = QLabel(slot)
            label.setBuddy(combo)
            grid.addWidget(label, row, column * 2)
            grid.addWidget(combo, row, column * 2 + 1)
        return group

    def _refresh_equipment(self, repository: SaveRepository | None) -> None:
        self.equipment_group.setEnabled(repository is not None)
        items = repository.list_accessible_inventory_items() if repository else []
        equipment = repository.get_player_equipment() if repository else empty_equipment()
        self._populate_equipment_combos(items, equipment)

    def _populate_equipment_combos(
        self,
        inventory_items: list[dict[str, Any]],
        equipment: dict[str, str],
    ) -> None:
        """Reloads all equipment dropdown choices."""

        used_counts = equipment_item_counts(equipment, inventory_items)

        for slot, combo in self.equipment_combos.items():
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("None", "")
            selected_name = str(equipment.get(slot, "") or "")

            for item in inventory_items:
                item_name = str(item.get("name", "") or "").strip()

                if not item_name or not item_is_valid_for_slot(item, slot):
                    continue

                is_selected_here = item_name.casefold() == selected_name.casefold()
                available_quantity = max(
                    0,
                    _safe_int(item.get("quantity", 0), 0)
                    - used_counts.get(item_name.casefold(), 0),
                )

                if is_selected_here or available_quantity > 0 or is_container(item):
                    combo.addItem(item_name, item_name)

            _set_combo_to_data(combo, selected_name)
            description = combo.accessibleDescription()
            combo.setToolTip(f"{selected_name}\n{description}" if selected_name else description)
            combo.blockSignals(False)

        self._remember_equipment_selection()

    def _equipment_changed(self, slot: str) -> None:
        """Enforces equipment constraints when a dropdown changes."""

        if self._changing_equipment:
            return

        repository = self.repository()
        if repository is None:
            return

        selected_name = str(self.equipment_combos[slot].currentData() or "")
        previous_name = self._equipment_selection.get(slot, "")
        self._changing_equipment = True

        try:
            if previous_name and previous_name.casefold() != selected_name.casefold():
                self._unequip_previous_item(previous_name)

            selected_item = self._inventory_item_by_name(selected_name)

            if selected_item is not None:
                metadata = item_metadata(selected_item)

                if is_container(selected_item):
                    self._clear_item_from_equipment(selected_name)
                    _set_combo_to_data(self.equipment_combos[slot], selected_name)
                elif str(metadata.get("item_type", "")).casefold() == "armor":
                    self._equip_armor_in_covered_slots(
                        selected_name,
                        list(metadata.get("covers_body_parts", [])),
                    )

            main_name = str(
                self.equipment_combos["Main Hand"].currentData() or ""
            )
            main_item = self._inventory_item_by_name(main_name)
            main_is_two_handed = (
                main_item is not None
                and item_metadata(main_item).get("weapon_hands") == "two-handed"
            )

            if main_is_two_handed:
                off_hand_name = str(
                    self.equipment_combos["Off Hand"].currentData() or ""
                )

                if slot == "Off Hand" and selected_name:
                    raise ValueError("A two-handed weapon occupies both hands.")

                if off_hand_name:
                    self._clear_item_from_equipment(off_hand_name)

            repository.set_player_equipment(
                {equipment_slot: combo.currentData() or ""
                 for equipment_slot, combo in self.equipment_combos.items()}
            )
        except ValueError as exc:
            self._refresh_equipment(repository)
            QMessageBox.warning(self, "Cannot change equipment", str(exc))
            return
        finally:
            self._changing_equipment = False
            self._remember_equipment_selection()

        self.refresh()
        self.notify_repository_changed()

    def _unequip_previous_item(self, item_name: str) -> None:
        """Clears every forced slot when the previous item was linked armor."""

        item = self._inventory_item_by_name(item_name)

        if (
            item is not None
            and str(item_metadata(item).get("item_type", "")).casefold() == "armor"
        ):
            self._clear_item_from_equipment(item_name)

    def _equip_armor_in_covered_slots(
        self,
        item_name: str,
        covered_slots: list[Any],
    ) -> None:
        """Equips one armor item into every slot its metadata covers."""

        clean_slots = [
            str(covered_slot)
            for covered_slot in covered_slots
            if str(covered_slot) in self.equipment_combos
        ]
        conflicting_items = {
            str(self.equipment_combos[covered_slot].currentData() or "")
            for covered_slot in clean_slots
        }
        conflicting_items.discard("")
        conflicting_items = {
            equipped_name
            for equipped_name in conflicting_items
            if equipped_name.casefold() != item_name.casefold()
        }

        for conflicting_item in conflicting_items:
            self._clear_item_from_equipment(conflicting_item)

        for covered_slot in clean_slots:
            _set_combo_to_data(
                self.equipment_combos[covered_slot],
                item_name,
            )

    def _clear_item_from_equipment(self, item_name: str) -> None:
        """Clears every slot currently occupied by the named item."""

        folded_name = item_name.casefold()

        for combo in self.equipment_combos.values():
            equipped_name = str(combo.currentData() or "")

            if equipped_name.casefold() == folded_name:
                _set_combo_to_data(combo, "")

    def _remember_equipment_selection(self) -> None:
        """Stores the current dropdown state for the next user change."""

        self._equipment_selection = {
            slot: str(combo.currentData() or "")
            for slot, combo in self.equipment_combos.items()
        }

    def _inventory_item_by_name(self, name: str) -> dict[str, Any] | None:
        """Finds one current inventory item by name."""

        repository = self.repository()

        if repository is None or not name:
            return None

        for item in repository.list_accessible_inventory_items():
            if str(item.get("name", "")).casefold() == name.casefold():
                return item

        return None

    def _build_playtesting_item_editor(self) -> QGroupBox:
        """Builds manual item controls used only by the Playtesting build."""

        self.item_name_input = QLineEdit()
        self.item_type_combo = QComboBox()
        self.item_type_combo.addItem("General Item", "Item")
        self.item_type_combo.addItem("Weapon", "Weapon")
        self.item_type_combo.addItem("Armor / Shield", "Armor")
        self.item_type_combo.addItem("Ammunition", "Ammunition")
        self.item_type_combo.addItem("Container", "Container")
        self.item_type_combo.addItem("Vehicle", "Vehicle")
        self.item_type_combo.currentIndexChanged.connect(
            lambda _index: self._sync_item_editor_type()
        )
        self.item_quantity_input = QSpinBox()
        self.item_quantity_input.setRange(1, 9999)
        self.item_quantity_input.setValue(1)
        self.item_quantity_unit_input = QLineEdit("each")
        self.item_storage_location_combo = QComboBox()
        self.item_storage_location_combo.setEditable(True)
        self.item_storage_location_combo.addItem("Actively Carried", "actively_carried")
        self.item_storage_location_combo.addItem("Home", "home")
        self.item_value_input = QSpinBox()
        self.item_value_input.setRange(0, 999999999)
        self.item_description_input = QLineEdit()
        self.item_weight_input = QDoubleSpinBox()
        self.item_capacity_input = QDoubleSpinBox()
        for control in (self.item_weight_input, self.item_capacity_input):
            control.setRange(-1, 1_000_000_000)
            control.setDecimals(4)
            control.setSuffix(" lb")
            control.setSpecialValueText("Unspecified")
            control.setValue(-1)
        self.item_moveable_checkbox = QCheckBox("Can be moved")
        self.item_moveable_checkbox.setChecked(True)
        self.item_storable_checkbox = QCheckBox("Can be stored in containers")
        self.item_storable_checkbox.setChecked(True)

        self.weapon_hands_combo = QComboBox()
        self.weapon_hands_combo.addItem("One-handed", "one-handed")
        self.weapon_hands_combo.addItem("Two-handed", "two-handed")
        self.ammunition_type_name_input = QLineEdit()
        self.ammunition_type_name_input.setPlaceholderText(
            "Type matched by a weapon, e.g. 9mm Round"
        )

        self.armor_body_parts_input = QLineEdit("Torso")
        self.armor_body_parts_input.setPlaceholderText(
            "Head, Torso, Arms, Hands, Legs, Feet, Off Hand"
        )

        save_button = QPushButton("Add Item")
        save_button.clicked.connect(self._save_playtesting_item)
        self.save_item_button = save_button
        remove_button = QPushButton("Remove Selected Item")
        remove_button.clicked.connect(self._remove_selected_item)
        clear_button = QPushButton("Clear Editor")
        clear_button.clicked.connect(self._clear_item_editor)

        general_form = QFormLayout()
        general_form.addRow("Name:", self.item_name_input)
        general_form.addRow("Type:", self.item_type_combo)
        general_form.addRow("Quantity:", self.item_quantity_input)
        general_form.addRow("Unit:", self.item_quantity_unit_input)
        general_form.addRow("Storage:", self.item_storage_location_combo)
        general_form.addRow("Weight per unit:", self.item_weight_input)
        general_form.addRow("Cargo capacity:", self.item_capacity_input)
        general_form.addRow("Moveable:", self.item_moveable_checkbox)
        general_form.addRow("Storable:", self.item_storable_checkbox)
        general_form.addRow("Value (base units):", self.item_value_input)
        general_form.addRow("Description:", self.item_description_input)

        self.weapon_group = QGroupBox("Weapon Metadata")
        weapon_form = QFormLayout()
        weapon_form.addRow("Hands:", self.weapon_hands_combo)
        self.weapon_group.setLayout(weapon_form)

        self.armor_group = QGroupBox("Armor Metadata")
        armor_form = QFormLayout()
        armor_form.addRow("Covers:", self.armor_body_parts_input)
        self.armor_group.setLayout(armor_form)

        self.ammunition_group = QGroupBox("Ammunition Metadata")
        ammunition_form = QFormLayout()
        ammunition_form.addRow(
            "Ammunition Type:",
            self.ammunition_type_name_input,
        )
        self.ammunition_group.setLayout(ammunition_form)

        editor_layout = QVBoxLayout()
        editor_layout.addLayout(general_form)
        editor_layout.addWidget(self.weapon_group)
        editor_layout.addWidget(self.armor_group)
        editor_layout.addWidget(self.ammunition_group)
        editor_layout.addWidget(_button_row(save_button, remove_button, clear_button))

        editor = QGroupBox("Playtesting Item Editor")
        editor.setLayout(editor_layout)
        self._sync_item_editor_type()
        return editor

    def refresh(self) -> None:
        """Reloads the location panels and their item buttons."""

        repository = self.repository()

        self._refresh_equipment(repository)
        if repository is not self._selection_repository:
            self._move_selection.clear()
            self._selection_repository = repository
        self._update_move_selection()
        if repository is None:
            self.currency_label.setText("Currency: 0")
            self.carrying_label.clear()
            self._inventory_items.clear()
            self._catalog_by_name.clear()
            self._replace_location_panels({})
            return

        items = repository.list_inventory_items()
        access = repository.inventory_access()
        load = repository.inventory_load()
        current_location = str(repository.get_state_value("location", "")).strip().casefold()
        lines = [f"Carrying: {load['weight_lb']:g} / {load['capacity_lb']:g} lb · {load['remaining_lb']:g} lb remaining"]
        for key, cargo in load["cargo"].items():
            container_access = access.get(key, {})
            if (container_access.get("known")
                    and str(container_access.get("physical_location", "")).strip().casefold() == current_location
                    and (cargo["equipped"] or cargo["capacity_lb"])):
                limit = f" / {cargo['capacity_lb']:g}" if cargo["capacity_lb"] is not None else ""
                relief = " · equipped cargo excluded from carry weight" if cargo["equipped"] else ""
                lines.append(f"{cargo['name']}: {cargo['weight_lb']:g}{limit} lb cargo{relief}")
        if load['unweighed_item_count']:
            lines.append(f"{load['unweighed_item_count']} inventory record(s) have unspecified weights; totals exclude those weights.")
        self.carrying_label.setText("\n".join(lines))
        denominations = repository.get_currency_denominations()
        self._denominations = denominations
        catalog = repository.list_item_catalog()
        self._catalog_by_name = {
            str(entry.get("name", "")).casefold(): entry
            for entry in catalog
            if str(entry.get("name", "")).strip()
        }
        catalog_by_uuid = {
            str(entry.get("metadata", {}).get("item_uuid", "")): entry
            for entry in catalog
            if isinstance(entry.get("metadata"), dict)
            and str(entry.get("metadata", {}).get("item_uuid", "")).strip()
        }
        balance_base_units = _safe_int(
            repository.get_state_value("currency.balance", "0"),
            0,
        )
        self.currency_label.setText(
            f"Currency: {format_currency_amount(balance_base_units, denominations)}"
        )
        grouped_items: dict[str, list[dict[str, Any]]] = {}
        self._inventory_items = {}
        for raw_item in items:
            if not access[str(raw_item["id"])]["known"]:
                continue
            item = dict(raw_item)
            item.update(access[str(item["id"])])
            metadata = item.get("metadata", {})
            item_uuid = (
                str(metadata.get("item_uuid", ""))
                if isinstance(metadata, dict)
                else ""
            )
            item["catalog_entry"] = (
                catalog_by_uuid.get(item_uuid)
                or self._catalog_by_name.get(str(item.get("name", "")).casefold())
            )
            name = str(item.get("name", ""))
            if is_vehicle(item):
                item["category"] = "Vehicle"
                grouped_items.setdefault(name, [])
            if name:
                self._inventory_items[name.casefold()] = item
            location = " ".join(
                str(item.get("storage_location", "actively_carried") or "actively_carried")
                .strip()
                .split()
            )[:120] or "actively_carried"
            grouped_items.setdefault(location, []).append(item)

        self._move_selection.intersection_update(
            str(item["id"]) for group in grouped_items.values() for item in group
            if item.get("available") is not False and storage_metadata(item).get("moveable", True) is True
        )
        self._update_move_selection()
        self._replace_location_panels(grouped_items)
        self._update_open_move_buttons()

    def _replace_location_panels(
        self,
        grouped_items: dict[str, list[dict[str, Any]]],
    ) -> None:
        """Rebuilds the modular location-card grid."""

        while self.inventory_panel_layout.count():
            layout_item = self.inventory_panel_layout.takeAt(0)
            if layout_item is None:
                continue
            widget = layout_item.widget()
            if widget is not None:
                widget.deleteLater()

        self.location_panels.clear()
        if not grouped_items:
            empty_label = QLabel("No inventory items are currently stored.")
            empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.inventory_panel_layout.addWidget(empty_label, 0, 0, 1, 4)
            return

        def location_key(location: str) -> tuple[int, str]:
            folded = location.casefold()
            priority = 0 if folded == "actively_carried" else 1 if folded == "home" else 2
            return priority, folded

        ordered_locations = sorted(grouped_items, key=location_key)
        location_count = len(ordered_locations)
        for index, location in enumerate(ordered_locations):
            (
                sort_field,
                sort_descending,
                secondary_sort_field,
                secondary_sort_descending,
            ) = self._location_sort_settings.get(
                location,
                ("name", False, "", False),
            )

            def remember_sort(
                field: str,
                descending: bool,
                secondary_field: str,
                secondary_descending: bool,
                panel_location: str = location,
            ) -> None:
                self._remember_location_sort(
                    panel_location,
                    field,
                    descending,
                    secondary_field,
                    secondary_descending,
                )

            panel = InventoryLocationPanel(
                location,
                grouped_items[location],
                self._open_item_details,
                sort_field=sort_field,
                sort_descending=sort_descending,
                secondary_sort_field=secondary_sort_field,
                secondary_sort_descending=secondary_sort_descending,
                on_sort_changed=remember_sort,
                denominations=self._denominations,
                selected_item_ids=self._move_selection,
                on_selection_changed=lambda _item_id, _checked: self._update_move_selection(),
            )
            is_unpaired_final_panel = location_count % 2 == 1 and index == location_count - 1
            column = 1 if is_unpaired_final_panel else (0 if index % 2 == 0 else 2)
            self.inventory_panel_layout.addWidget(panel, index // 2, column, 1, 2)
            self.location_panels.append(panel)

        for column in range(4):
            self.inventory_panel_layout.setColumnStretch(column, 1)

    def _remember_location_sort(
        self,
        location: str,
        sort_field: str,
        sort_descending: bool,
        secondary_sort_field: str,
        secondary_sort_descending: bool,
    ) -> None:
        """Keeps each location's sort choice across inventory refreshes."""

        self._location_sort_settings[location] = (
            sort_field,
            sort_descending,
            secondary_sort_field,
            secondary_sort_descending,
        )

    def _open_item_details(self, item: dict[str, Any]) -> None:
        """Opens or raises a resizable, modeless item-detail pop-out."""

        selected_name = str(item.get("name", ""))
        self._selected_item_name = selected_name
        if self.playtesting_tools:
            self._load_selected_item(selected_name)
        catalog_entry = item.get("catalog_entry")
        repository = self.repository()
        image_subject_key = str(
            (item.get("metadata") or {}).get("item_uuid", "")
            if isinstance(item.get("metadata"), dict)
            else ""
        ).strip() or selected_name.casefold()
        image_asset = (
            repository.get_visual_asset(
                "inventory",
                image_subject_key,
            )
            if repository is not None and selected_name
            else None
        )
        dialog_key = str(item.get("id", "") or "").strip() or selected_name.casefold()
        existing_dialog = self._item_detail_dialogs.get(dialog_key)
        if existing_dialog is not None:
            if existing_dialog.isVisible():
                existing_dialog.raise_()
                existing_dialog.activateWindow()
                return
            self._item_detail_dialogs.pop(dialog_key, None)
            existing_dialog.deleteLater()

        dialog = InventoryItemDetailsDialog(
            item=item,
            catalog_entry=catalog_entry if isinstance(catalog_entry, dict) else None,
            image_path=self.visual_asset_path(image_asset),
            on_select_image=lambda: self.choose_visual_asset(
                "inventory", image_subject_key
            ),
            on_create_image=(
                lambda: self.create_visual_asset("inventory", image_subject_key)
            )
            if self.visual_asset_generation_enabled()
            else None,
            show_structured_details=self.playtesting_tools,
            on_move=lambda: self._move_item(str(item["id"])),
            move_disabled_reason=self._move_disabled_reason(item),
            parent=self,
        )
        self.add_copy_image_prompt_button(dialog, "inventory", image_subject_key)
        dialog.finished.connect(
            lambda _result, key=dialog_key: self._item_detail_dialogs.pop(key, None)
        )
        self._item_detail_dialogs[dialog_key] = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _move_disabled_reason(self, item: dict[str, Any]) -> str:
        if storage_metadata(item).get("moveable", True) is not True:
            return "Item cannot be moved/stored."
        if item.get("available") is False:
            return str(item.get("access_reason") or "Item is not currently accessible.")
        repository = self.repository()
        if repository is None:
            return "No save is open."
        if not repository.inventory_move_quantity_options(str(item["id"])):
            error = move_error(str(item["id"]), "actively_carried", repository.list_inventory_items(), repository.get_state_value("location", ""), repository.player_carrying_capacity_lb(), repository.get_travel_locations())
            return error or "No accessible destinations with enough cargo capacity. Open a nearby container first."
        return ""

    def _update_move_selection(self) -> None:
        count = len(self._move_selection)
        self.selection_label.setText(f"{count} selected")
        self.move_selected_button.setEnabled(count > 0)
        self.clear_selection_button.setEnabled(count > 0)

    def _clear_move_selection(self) -> None:
        self._move_selection.clear()
        for panel in self.location_panels:
            for checkbox in panel.item_checkboxes.values():
                checkbox.setChecked(False)
        self._update_move_selection()

    def _move_selected_items(self) -> None:
        repository = self.repository()
        if repository is None or not self._move_selection:
            return
        item_ids = sorted(self._move_selection)
        destinations = repository.inventory_batch_move_destinations(item_ids)
        if not destinations:
            QMessageBox.information(self, "Move Selected Items",
                                    "No destination can accept the complete selection. Check access and remaining capacity.")
            return
        dialog = InventoryMoveDialog(destinations, parent=self, item_count=len(item_ids))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            repository.move_inventory_items(item_ids, str(dialog.destination_combo.currentData()))
        except ValueError as error:
            QMessageBox.warning(self, "Cannot Move Selected Items", str(error))
            return
        self._move_selection.clear()
        for item_id, details in list(self._item_detail_dialogs.items()):
            details.close()
        self.refresh()
        self.notify_repository_changed()

    def _move_item(self, item_id: str) -> None:
        repository = self.repository()
        if repository is None:
            return
        options = repository.inventory_move_quantity_options(item_id)
        if not options:
            QMessageBox.information(self, "Move Item", "No accessible destinations are available.")
            return
        item = next((row for row in self._inventory_items.values() if str(row["id"]) == item_id), None)
        quantity_limits = (
            {destination: limit for _, destination, limit in options}
            if item is not None and item["quantity"] > 1 and not is_container(item) else None
        )
        dialog = InventoryMoveDialog([(label, destination) for label, destination, _ in options],
                                     parent=self, quantity_limits=quantity_limits)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            repository.move_inventory_item(item_id, str(dialog.destination_combo.currentData()),
                                           quantity=dialog.move_quantity())
        except ValueError as error:
            QMessageBox.warning(self, "Cannot Move Item", str(error))
            return
        self.refresh()
        self.notify_repository_changed()
        existing = self._item_detail_dialogs.get(item_id)
        if existing is not None:
            existing.close()

    def _update_open_move_buttons(self) -> None:
        """Keep modeless dialogs honest after travel or another inventory change."""
        by_id = {str(item["id"]): item for item in self._inventory_items.values()}
        for item_id, dialog in list(self._item_detail_dialogs.items()):
            item = by_id.get(item_id)
            reason = self._move_disabled_reason(item) if item else "Item is no longer accessible in inventory."
            dialog.move_button.setEnabled(not reason)
            dialog.move_button.setToolTip(reason or "Move this item to an accessible container")

    def _sync_item_editor_type(self) -> None:
        """Shows metadata fields for the selected playtesting item type."""

        item_type = str(self.item_type_combo.currentData() or "Item")
        self.weapon_group.setVisible(item_type == "Weapon")
        self.armor_group.setVisible(item_type == "Armor")
        self.ammunition_group.setVisible(item_type == "Ammunition")

    def _load_selected_item(self, selected_name: str | None = None) -> None:
        """Loads one clicked inventory item into the playtesting editor."""

        if not self.playtesting_tools or self._loading_item_editor:
            return

        repository = self.repository()

        selected_name = str(selected_name or self._selected_item_name).strip()
        if not selected_name or repository is None:
            return

        selected_item = self._inventory_items.get(selected_name.casefold())

        if selected_item is None:
            return

        metadata = item_metadata(selected_item)
        item_type = str(metadata.get("item_type", "Item"))
        self._selected_item_name = selected_name
        self.item_name_input.setText(inventory_item_base_name(selected_item))
        _set_combo_to_data(self.item_type_combo, item_type)
        self.item_quantity_input.setValue(max(1, int(selected_item.get("quantity", 1))))
        self.item_quantity_unit_input.setText(str(selected_item.get("quantity_unit", "each")))
        storage_value = str(selected_item.get("storage_location", "actively_carried") or "actively_carried").strip()
        if storage_value.casefold() in {"home", "actively_carried"}:
            _set_combo_to_data(self.item_storage_location_combo, storage_value)
        else:
            self.item_storage_location_combo.setEditText(storage_value)
        self.item_value_input.setValue(max(0, int(selected_item.get("value_base_units", 0))))
        self.item_description_input.setText(str(selected_item.get("description", "")))
        self.item_weight_input.setValue(metadata.get("weight_lb", -1))
        self.item_capacity_input.setValue(metadata.get("carrying_capacity_lb", -1))
        self.item_moveable_checkbox.setChecked(metadata.get("moveable", True))
        self.item_storable_checkbox.setChecked(metadata.get("storable", True))
        _set_combo_to_data(
            self.weapon_hands_combo,
            str(metadata.get("weapon_hands", "one-handed")),
        )
        self.ammunition_type_name_input.setText(
            str(metadata.get("ammunition_type", selected_name))
        )
        self.armor_body_parts_input.setText(
            ", ".join(str(part) for part in metadata.get("covers_body_parts", []))
        )
        self.save_item_button.setText("Update Item")
        self._sync_item_editor_type()

    def _save_playtesting_item(self) -> None:
        """Adds or updates one manually defined inventory item."""

        repository = self.repository()

        if repository is None:
            return

        name = self.item_name_input.text().strip()

        if not name:
            QMessageBox.warning(self, "Missing Item Name", "Enter an item name.")
            return

        item_type = str(self.item_type_combo.currentData() or "Item")
        metadata: dict[str, Any] = {"item_type": item_type, "moveable": self.item_moveable_checkbox.isChecked(), "storable": self.item_storable_checkbox.isChecked()}

        for field, control in (("weight_lb", self.item_weight_input), ("carrying_capacity_lb", self.item_capacity_input)):
            if control.value() >= 0:
                metadata[field] = control.value()

        if item_type == "Weapon":
            metadata.update(
                {
                    "weapon_hands": (
                        self.weapon_hands_combo.currentData() or "one-handed"
                    ),
                }
            )
        elif item_type == "Armor":
            metadata.update(
                {
                    "covers_body_parts": _split_list(
                        self.armor_body_parts_input.text()
                    ),
                }
            )
        elif item_type == "Ammunition":
            metadata["ammunition_type"] = (
                self.ammunition_type_name_input.text().strip() or name
            )

        metadata["quantity_unit"] = self.item_quantity_unit_input.text().strip() or "each"
        metadata["storage_location"] = (
            self.item_storage_location_combo.currentText().strip()[:120]
            or "actively_carried"
        )

        try:
            if self._selected_item_name:
                selected_item = self._inventory_items.get(self._selected_item_name.casefold())
                if selected_item is not None and name == inventory_item_base_name(selected_item):
                    name = self._selected_item_name
                repository.modify_inventory_item(
                    target_name=self._selected_item_name,
                    new_name=name,
                    category=item_type,
                    description=self.item_description_input.text().strip(),
                    quantity=self.item_quantity_input.value(),
                    value_base_units=self.item_value_input.value(),
                    metadata=metadata,
                )
            else:
                repository.add_inventory_item(
                    name,
                    item_type,
                    self.item_quantity_input.value(),
                    self.item_description_input.text().strip(),
                    self.item_value_input.value(),
                    metadata=metadata,
                )

        except ValueError as error:
            QMessageBox.warning(self, "Cannot Save Item", str(error))
            return

        self._selected_item_name = name
        self.refresh()
        self.notify_repository_changed()

    def _remove_selected_item(self) -> None:
        """Removes the selected inventory stack."""

        repository = self.repository()

        if repository is None or not self._selected_item_name:
            return

        selected_item = next(
            (
                item
                for item in repository.list_inventory_items()
                if str(item.get("name", "")).casefold()
                == self._selected_item_name.casefold()
            ),
            None,
        )

        if selected_item is None:
            return

        repository.remove_inventory_item(
            self._selected_item_name,
            max(1, int(selected_item.get("quantity", 1))),
        )
        self._clear_item_editor()
        self.refresh()
        self.notify_repository_changed()

    def _clear_item_editor(self) -> None:
        """Resets the manual item editor to a blank new item."""

        self._selected_item_name = ""
        self._loading_item_editor = True

        try:
            self.item_name_input.clear()
            _set_combo_to_data(self.item_type_combo, "Item")
            self.item_quantity_input.setValue(1)
            self.item_value_input.setValue(0)
            self.item_description_input.clear()
            self.item_weight_input.setValue(-1)
            self.item_capacity_input.setValue(-1)
            self.item_moveable_checkbox.setChecked(True)
            self.item_storable_checkbox.setChecked(True)
            _set_combo_to_data(self.weapon_hands_combo, "one-handed")
            self.ammunition_type_name_input.clear()
            self.armor_body_parts_input.setText("Torso")
            self.save_item_button.setText("Add Item")
            self._sync_item_editor_type()
        finally:
            self._loading_item_editor = False
