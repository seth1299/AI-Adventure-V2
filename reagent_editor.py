"""Standalone desktop editor for AI Adventure's bundled reagent examples."""

from __future__ import annotations

import csv
import io
import re
import tkinter as tk
from pathlib import Path
from tempfile import NamedTemporaryFile
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText


CSV_PATH = Path(__file__).resolve().parent / "ai_adventure" / "data" / "reagents" / "examples.csv"
FIELDS = ("name", "habitats", "genre", "description", "craft_types", "possible_uses")
HABITATS = (
    "agriculture", "cave", "coast", "desert", "forest", "grassland", "industrial",
    "mountain", "river", "tundra", "urban", "wetland",
)
GENRES = {"any": "Any", "fantasy": "Fantasy", "sci_fi": "Sci-Fi"}
FILTER_LABELS = {
    "habitats": "Habitat", "genre": "Genre", "craft_types": "Craft Type", "possible_uses": "Possible Use",
}
TABLE_COLUMNS = ("name", *FILTER_LABELS)
TABLE_HEADINGS = ("Name", "Habitats", "Genre", "Craft Types", "Possible Uses")


def split_values(value: str, separator: str = "|") -> list[str]:
    return [part.strip() for part in value.split(separator) if part.strip()]


def proper_case(value: str) -> str:
    text = value.replace("_", " ")
    return text.title() if text.islower() else text


def display_values(row: dict[str, str], field: str) -> list[str]:
    value = row[field]
    if field == "genre":
        return [GENRES.get(value, proper_case(value))] if value else []
    values = split_values(value)
    return values if field == "possible_uses" else [proper_case(part) for part in values]


def display_row(row: dict[str, str]) -> tuple[str, ...]:
    return (proper_case(row["name"]), *(", ".join(display_values(row, field)) for field in FILTER_LABELS))


class ReagentCsv:
    """Read and replace whole CSV records while preserving the existing column order."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.original = path.read_bytes()
        text = self.original.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        self.fields = reader.fieldnames or []
        if len(set(self.fields)) != len(self.fields) or not set(FIELDS).issubset(self.fields):
            raise ValueError("The CSV must contain these columns once each: " + ", ".join(FIELDS))
        self.rows = list(reader)
        if any(None in row or None in row.values() for row in self.rows):
            raise ValueError("Every reagent row must have the same number of columns as the header.")

    def save_row(self, index: int | None, values: dict[str, str]) -> int:
        for field, label in (("name", "Name"), ("habitats", "Habitat"),
                             ("genre", "Genre"), ("description", "Description"), ("craft_types", "Craft type")):
            if not values[field].strip():
                raise ValueError(f"Enter a value for {label}.")
        name = values["name"].strip().casefold()
        if any(i != index and row["name"].strip().casefold() == name for i, row in enumerate(self.rows)):
            raise ValueError("A reagent with that name already exists.")

        updated = self.rows.copy()
        if index is None:
            index = len(updated)
            updated.append({**dict.fromkeys(self.fields, ""), **values})
        else:
            updated[index] = {**updated[index], **values}

        encoding = "utf-8-sig" if self.original.startswith(b"\xef\xbb\xbf") else "utf-8"
        line_end = "\r\n" if b"\r\n" in self.original else "\n"
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, delete=False, mode="w", encoding=encoding, newline="") as stream:
                temporary = Path(stream.name)
                writer = csv.DictWriter(stream, fieldnames=self.fields, lineterminator=line_end)
                writer.writeheader()
                writer.writerows(updated)
            contents = temporary.read_bytes()
            if self.path.read_bytes() != self.original:
                raise ValueError("The CSV changed on disk. Close this dialog and reload the file before editing again.")
            temporary.replace(self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        self.original = contents
        self.rows = updated
        return index


class ReagentEditorApp:
    """Browse, add, and edit examples in the project CSV."""

    def __init__(self, root: tk.Tk, path: Path = CSV_PATH) -> None:
        self.root = root
        self.path = path
        self.document = ReagentCsv(path)
        self.sort_column = "name"
        self.sort_descending = False
        root.title("AI Adventure Reagent Editor")
        root.geometry("1120x600")
        root.minsize(760, 420)

        outer = ttk.Frame(root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        toolbar = ttk.Frame(outer)
        toolbar.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(toolbar, text="Search").pack(side=tk.LEFT)
        self.search = tk.StringVar()
        ttk.Entry(toolbar, textvariable=self.search).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 12))
        ttk.Button(toolbar, text="Reload", command=self.reload).pack(side=tk.RIGHT, padx=(6, 0))
        self.edit_button = ttk.Button(toolbar, text="Edit Selected…", command=self.edit_selected)
        self.edit_button.pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(toolbar, text="Add Reagent…", command=lambda: self.edit()).pack(side=tk.RIGHT)

        filter_bar = ttk.Frame(outer)
        filter_bar.pack(fill=tk.X, pady=(0, 10))
        self.filters: dict[str, ttk.Combobox] = {}
        for column, (field, label) in enumerate(FILTER_LABELS.items()):
            ttk.Label(filter_bar, text=label).grid(row=0, column=column, sticky="w")
            combo = ttk.Combobox(filter_bar, state="readonly", width=14)
            combo.grid(row=1, column=column, sticky="ew", padx=(0, 8), pady=(3, 0))
            combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
            self.filters[field] = combo
            filter_bar.columnconfigure(column, weight=2 if field == "possible_uses" else 1)
        ttk.Button(filter_bar, text="Clear Filters", command=self.clear_filters).grid(row=1, column=len(self.filters))

        table_frame = ttk.Frame(outer)
        table_frame.pack(fill=tk.BOTH, expand=True)
        self.table = ttk.Treeview(table_frame, columns=TABLE_COLUMNS, show="headings", selectmode="browse")
        for key, width in zip(TABLE_COLUMNS, (165, 145, 80, 200, 310)):
            self.table.heading(key, command=lambda field=key: self.sort_by(field))
            self.table.column(key, width=width, minwidth=60, stretch=key != "genre")
        scrollbar = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.table.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.table.bind("<<TreeviewSelect>>", lambda _event: self.sync_edit_button())
        self.table.bind("<Return>", lambda _event: self.edit_selected())
        self.table.bind("<Double-1>", self.edit_clicked_row)

        self.status = tk.StringVar()
        ttk.Label(outer, textvariable=self.status).pack(anchor=tk.W, pady=(8, 0))
        self.search.trace_add("write", lambda *_args: self.refresh())
        self.update_filter_choices()
        self.refresh()

    def reload(self) -> None:
        try:
            self.document = ReagentCsv(self.path)
        except (OSError, UnicodeError, csv.Error, ValueError) as error:
            messagebox.showerror("Could not reload reagents", str(error), parent=self.root)
            return
        self.table.selection_remove(*self.table.selection())
        self.update_filter_choices()
        self.refresh()

    def update_filter_choices(self) -> None:
        for field, combo in self.filters.items():
            active = combo.get().casefold() if combo.current() > 0 else ""
            labels = {
                label.casefold(): label
                for row in self.document.rows for label in display_values(row, field)
            }
            ordered = sorted(labels)
            combo.configure(values=("All", *(labels[key] for key in ordered)))
            combo.current(ordered.index(active) + 1 if active in labels else 0)

    def clear_filters(self) -> None:
        for combo in self.filters.values():
            combo.current(0)
        self.refresh()

    def sort_by(self, field: str) -> None:
        self.sort_descending = field == self.sort_column and not self.sort_descending
        self.sort_column = field
        self.refresh()

    def matches_filters(self, row: dict[str, str]) -> bool:
        return all(
            combo.current() == 0 or combo.get().casefold() in map(str.casefold, display_values(row, field))
            for field, combo in self.filters.items()
        )

    def refresh(self, selected: int | None = None) -> None:
        if selected is None and (selection := self.table.selection()):
            selected = int(selection[0])
        self.table.delete(*self.table.get_children())
        query = self.search.get().strip().casefold()
        visible = []
        for index, row in enumerate(self.document.rows):
            if not self.matches_filters(row):
                continue
            labels = display_row(row)
            if query in " ".join((*labels, row["description"])).casefold():
                visible.append((index, labels))

        sort_index = TABLE_COLUMNS.index(self.sort_column)
        visible.sort(key=lambda entry: entry[1][0].casefold())
        visible.sort(key=lambda entry: entry[1][sort_index].casefold(), reverse=self.sort_descending)
        for index, labels in visible:
            self.table.insert("", tk.END, iid=str(index), values=labels)
        arrow = "↓" if self.sort_descending else "↑"
        for field, title in zip(TABLE_COLUMNS, TABLE_HEADINGS):
            self.table.heading(field, text=f"{title} {arrow}" if field == self.sort_column else title)

        if selected is not None and self.table.exists(str(selected)):
            self.table.selection_set(str(selected))
            self.table.focus(str(selected))
            self.table.see(str(selected))
        self.sync_edit_button()
        self.status.set(f"{len(visible)} of {len(self.document.rows)} reagents · {self.path.name}")

    def sync_edit_button(self) -> None:
        self.edit_button.configure(state=tk.NORMAL if self.table.selection() else tk.DISABLED)

    def edit_clicked_row(self, event: tk.Event) -> None:
        if row_id := self.table.identify_row(event.y):
            self.edit(int(row_id))

    def edit_selected(self) -> None:
        if selected := self.table.selection():
            self.edit(int(selected[0]))

    def edit(self, index: int | None = None) -> None:
        row = self.document.rows[index] if index is not None else dict.fromkeys(FIELDS, "")
        dialog = tk.Toplevel(self.root)
        dialog.title("Edit Reagent" if index is not None else "Add Reagent")
        dialog.transient(self.root)
        dialog.minsize(555, 0)
        form = ttk.Frame(dialog, padding=12)
        form.pack(fill=tk.BOTH, expand=True)
        form.columnconfigure(1, weight=1)

        def field(label: str, row_number: int, widget: tk.Widget) -> None:
            ttk.Label(form, text=label).grid(row=row_number, column=0, sticky="nw", padx=(0, 14), pady=5)
            widget.grid(row=row_number, column=1, sticky="ew", pady=5)

        shown_name, _, shown_genre, shown_crafts, _ = display_row(row)
        name = tk.StringVar(value=shown_name)
        name_entry = ttk.Entry(form, textvariable=name)
        field("Name", 0, name_entry)

        habitat_panel = ttk.Frame(form)
        existing_habitats = split_values(row["habitats"])
        habitat_choices = sorted(set(HABITATS).union(existing_habitats))
        habitat_flags = {}
        for i, habitat in enumerate(habitat_choices):
            flag = tk.BooleanVar(value=habitat in existing_habitats)
            habitat_flags[habitat] = flag
            ttk.Checkbutton(habitat_panel, text=proper_case(habitat), variable=flag).grid(
                row=i // 3, column=i % 3, sticky="w", padx=(0, 10),
            )
        field("Habitats", 1, habitat_panel)

        genre_labels = {label: slug for slug, label in GENRES.items()}
        if row["genre"]:
            genre_labels[shown_genre] = row["genre"]
        genre = tk.StringVar(value=shown_genre or GENRES["any"])
        field("Genre", 2, ttk.Combobox(form, textvariable=genre, values=list(genre_labels)))

        crafts = tk.StringVar(value=shown_crafts)
        field("Craft types", 3, ttk.Entry(form, textvariable=crafts))
        ttk.Label(form, text="Separate craft types with commas.").grid(row=4, column=1, sticky="w")

        description = ScrolledText(form, width=42, height=4, wrap=tk.WORD)
        description.insert("1.0", row["description"])
        field("Description", 5, description)
        uses = ScrolledText(form, width=42, height=5, wrap=tk.WORD)
        uses.insert("1.0", "\n".join(split_values(row["possible_uses"])))
        field("Possible uses", 6, uses)
        ttk.Label(form, text="Enter one use per line.").grid(row=7, column=1, sticky="w")

        def save() -> None:
            habitats = [habitat for habitat in existing_habitats if habitat_flags[habitat].get()]
            habitats.extend(habitat for habitat, flag in habitat_flags.items() if flag.get() and habitat not in habitats)
            typed_genre = genre.get().strip()
            genre_slug = genre_labels.get(typed_genre, re.sub(r"[^a-z0-9]+", "_", typed_genre.casefold()).strip("_"))
            typed_crafts = crafts.get().strip()
            craft_types = row["craft_types"]
            if typed_crafts != shown_crafts:
                craft_types = "|".join(split_values(typed_crafts.replace("|", ","), ","))
            values = {
                "name": row["name"] if name.get().strip() == shown_name else name.get().strip(),
                "habitats": "|".join(habitats),
                "genre": genre_slug,
                "description": description.get("1.0", "end-1c").strip(),
                "craft_types": craft_types,
                "possible_uses": "|".join(split_values(uses.get("1.0", "end-1c").replace("|", "\n"), "\n")),
            }
            try:
                saved_index = self.document.save_row(index, values)
            except (OSError, csv.Error, ValueError) as error:
                messagebox.showerror("Could not save reagent", str(error), parent=dialog)
                return
            dialog.destroy()
            self.update_filter_choices()
            self.refresh(saved_index)
            if not self.table.exists(str(saved_index)) and self.matches_filters(self.document.rows[saved_index]):
                self.search.set("")
                self.refresh(saved_index)
            message = f"Saved {proper_case(values['name'])} to {self.path.name}."
            if not self.table.exists(str(saved_index)):
                message += " Hidden by the active filters."
            self.status.set(message)

        actions = ttk.Frame(form)
        actions.grid(row=8, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(actions, text="Save Reagent", command=save).pack(side=tk.LEFT)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        dialog.grab_set()
        name_entry.focus_set()


def main() -> None:
    root = tk.Tk()
    try:
        ReagentEditorApp(root)
    except (OSError, UnicodeError, csv.Error, ValueError) as error:
        root.withdraw()
        messagebox.showerror("Could not open reagent examples", f"{CSV_PATH}\n\n{error}", parent=root)
        root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
