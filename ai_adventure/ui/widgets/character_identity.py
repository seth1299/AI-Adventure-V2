"""Shared controls for a player character's identity."""

from collections.abc import Mapping

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout, QHBoxLayout, QWidget

from ai_adventure.character_identity import (
    CM_PER_INCH, KG_PER_LB, MAX_CHARACTER_AGE, MAX_HEIGHT_CM, MAX_WEIGHT_LB,
    CharacterMeasurementValues, normalize_character_measurements, resolve_character_species,
)
from ai_adventure.ui.primitives import _NoWheelComboBox, _NoWheelSpinBox
from ai_adventure.world_species import SpeciesProfile


class CharacterSpeciesCombo(_NoWheelComboBox):
    def set_species(self, roster: list[SpeciesProfile], selected: str, *, default_to_roster: bool = True) -> None:
        names = [profile["name"] for profile in roster]
        if default_to_roster:
            selected = resolve_character_species(selected, roster)
        if selected and selected not in names:
            names.append(selected)
        with QSignalBlocker(self):
            self.clear()
            if not selected:
                self.addItem("Not specified", "")
            for name in names:
                self.addItem(name, name)
            self.setCurrentIndex(self.findData(selected))
        self.setEnabled(bool(names))


class CharacterAgeInput(_NoWheelSpinBox):
    def __init__(self) -> None:
        super().__init__()
        self.setRange(0, MAX_CHARACTER_AGE)
        self.setSpecialValueText("Not specified")
        self.setToolTip("Enter a positive whole number of years.")
        self.setKeyboardTracking(False)

    def age(self) -> int | None:
        return self.value() or None


class _MeasurementSpinBox(QDoubleSpinBox):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.setAccessibleName(name)
        self.setKeyboardTracking(False)

    def wheelEvent(self, event) -> None:
        event.ignore()


class CharacterMeasurementInput(QWidget):
    """A measurement input that retains its precision when the display unit changes."""

    changed = Signal()

    def __init__(self, *, height: bool) -> None:
        super().__init__()
        self._is_height = height
        self._value: float | None = None
        label = "Height" if height else "Weight"
        self.amount = _MeasurementSpinBox(label)
        self.unit_combo = _NoWheelComboBox()
        self.unit_combo.setAccessibleName(f"{label} unit")
        units = (("Feet and inches", "ft/in"), ("Centimeters", "cm")) if height else (
            ("Pounds", "lb"), ("Kilograms", "kg"),
        )
        for text, unit in units:
            self.unit_combo.addItem(text, unit)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.amount)
        self._inches = _MeasurementSpinBox("Height in inches") if height else None
        if self._inches is not None:
            self._inches.setRange(0, 11.99)
            self._inches.setSuffix(" in")
            layout.addWidget(self._inches)
            self._inches.valueChanged.connect(self._read_amount)
        layout.addWidget(self.unit_combo)
        layout.addStretch()
        self.setFocusProxy(self.amount)
        self.amount.valueChanged.connect(self._read_amount)
        self.unit_combo.currentIndexChanged.connect(self._change_unit)
        self._render_amount()

    def unit(self) -> str:
        return self.unit_combo.currentData()

    def value(self) -> float | None:
        return self._value

    def set_measurement(self, value: float | None, unit: str) -> None:
        self._value = value
        with QSignalBlocker(self.unit_combo):
            self.unit_combo.setCurrentIndex(self.unit_combo.findData(unit))
        self._render_amount()

    def _change_unit(self) -> None:
        self._render_amount()
        self.changed.emit()

    def _read_amount(self) -> None:
        amount = self.amount.value()
        if self.unit() == "ft/in" and self._inches is not None:
            amount = min(MAX_HEIGHT_CM, (12 * amount + self._inches.value()) * CM_PER_INCH)
        elif self.unit() == "kg":
            amount = min(MAX_WEIGHT_LB, amount / KG_PER_LB)
        self._value = round(amount, 6) or None
        self.changed.emit()

    def _render_amount(self) -> None:
        unit = self.unit()
        amount = self._value or 0.0
        feet_and_inches = unit == "ft/in"
        maximum = MAX_HEIGHT_CM if self._is_height else MAX_WEIGHT_LB
        suffix = unit
        if feet_and_inches:
            maximum = MAX_HEIGHT_CM / (12 * CM_PER_INCH)
            amount, inches = divmod(round(amount / CM_PER_INCH, 2), 12)
            suffix = "ft"
        elif unit == "kg":
            maximum *= KG_PER_LB
            amount *= KG_PER_LB

        with QSignalBlocker(self.amount):
            self.amount.setDecimals(0 if feet_and_inches else 2)
            self.amount.setRange(0, maximum)
            self.amount.setSpecialValueText("" if feet_and_inches else "Not specified")
            self.amount.setSuffix(f" {suffix}")
            self.amount.setValue(amount)
        if self._inches is not None:
            self._inches.setVisible(feet_and_inches)
            if feet_and_inches:
                with QSignalBlocker(self._inches):
                    self._inches.setValue(inches)

    def display_text(self) -> str:
        if self._value is None:
            return "Not specified"
        unit = self.unit()
        if unit == "ft/in" and self._inches is not None:
            return f"{int(self.amount.value())} ft {_display_decimal(self._inches.value())} in"
        return f"{_display_decimal(self.amount.value())} {unit}"


def _display_decimal(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


class CharacterMeasurements:
    """The same two form rows for the character sheet, library, wizard, and templates."""

    def __init__(self) -> None:
        self.height = CharacterMeasurementInput(height=True)
        self.weight = CharacterMeasurementInput(height=False)

    def add_rows(self, layout: QFormLayout) -> None:
        layout.addRow("Height:", self.height)
        layout.addRow("Weight:", self.weight)

    def set_profile(self, profile: Mapping[str, object]) -> None:
        values = normalize_character_measurements(profile)
        self.height.set_measurement(values["height_cm"], values["height_unit"])
        self.weight.set_measurement(values["weight_lb"], values["weight_unit"])

    def profile(self) -> CharacterMeasurementValues:
        return {
            "height_cm": self.height.value(), "height_unit": self.height.unit(),
            "weight_lb": self.weight.value(), "weight_unit": self.weight.unit(),
        }
