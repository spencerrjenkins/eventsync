"""Build a settings form from a plugin's options model, so new site types need no GUI code."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QFormLayout, QLineEdit, QSpinBox, QWidget

from eventsync.gui.widgets import label

_MAX_INT = 2_147_483_647


def _field_type(spec: Mapping[str, Any]) -> str:
    """The plain type of a field, seeing through ``Optional`` wrappers."""
    if "type" in spec:
        return str(spec["type"])
    for option in spec.get("anyOf", ()):
        if option.get("type") != "null":
            return str(option.get("type", "string"))
    return "string"


class SchemaForm(QWidget):
    """Edits one site's options. Advanced or unknown fields are kept but not shown."""

    changed = Signal()

    def __init__(self, schema: Mapping[str, Any], values: Mapping[str, Any]) -> None:
        super().__init__()
        self._values = dict(values)
        self._required = set(schema.get("required", ()))
        self._defaults = {
            name: spec["default"]
            for name, spec in schema.get("properties", {}).items()
            if "default" in spec
        }
        self._fields: dict[str, QWidget] = {}
        layout = QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for name, spec in schema.get("properties", {}).items():
            if spec.get("advanced"):
                continue
            field = self._build_field(name, spec, values)
            self._fields[name] = field
            title = str(spec.get("title") or name.replace("_", " ").capitalize())
            field.setAccessibleName(title)
            layout.addRow(f"{title}:", field)
            if spec.get("description"):
                layout.addRow("", label(str(spec["description"]), "Secondary"))

    def _build_field(
        self, name: str, spec: Mapping[str, Any], values: Mapping[str, Any]
    ) -> QWidget:
        current = values.get(name, spec.get("default"))
        if "enum" in spec:
            combo = QComboBox()
            combo.addItems([str(item) for item in spec["enum"]])
            combo.setCurrentText(str(current))
            combo.currentTextChanged.connect(lambda _text: self.changed.emit())
            return combo
        kind = _field_type(spec)
        if kind == "boolean":
            box = QCheckBox()
            box.setChecked(bool(current))
            box.toggled.connect(lambda _on: self.changed.emit())
            return box
        if kind == "integer":
            spin = QSpinBox()
            spin.setRange(int(spec.get("minimum", 0)), int(spec.get("maximum", _MAX_INT)))
            spin.setValue(int(current or 0))
            spin.valueChanged.connect(lambda _value: self.changed.emit())
            return spin
        edit = QLineEdit("" if current is None else str(current))
        edit.textChanged.connect(lambda _text: self.changed.emit())
        return edit

    def values(self) -> dict[str, Any]:
        """All options: those shown, and those left as they were.

        A field still at its default and absent from the file stays absent, so that merely
        opening a form changes nothing and later changes to a default still take effect.
        """
        result = dict(self._values)
        for name, field in self._fields.items():
            value = self._field_value(field)
            is_default = name in self._defaults and value == self._defaults[name]
            if (value in ("", None) and name not in self._required) or (
                is_default and name not in self._values
            ):
                result.pop(name, None)
            else:
                result[name] = value
        return result

    @staticmethod
    def _field_value(field: QWidget) -> Any:
        if isinstance(field, QComboBox):
            return field.currentText()
        if isinstance(field, QCheckBox):
            return field.isChecked()
        if isinstance(field, QSpinBox):
            return field.value()
        assert isinstance(field, QLineEdit)  # noqa: S101 - the only other kind built here.
        return field.text().strip()
