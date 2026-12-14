"""Serialize the existing Django form contract for the React management pages."""

import json

from django import forms
from django.http import JsonResponse


def _field_description(field):
    """Return a useful description even when a legacy form omitted help text."""
    text = str(field.help_text).strip()
    if text:
        return text
    label = str(field.label or field.name).strip().rstrip(":").lower()
    widget = field.field.widget
    if getattr(widget, "allow_multiple_selected", False):
        return f"Optional. Select one or more values for {label}."
    if isinstance(widget, forms.CheckboxInput):
        return f"Enable this option to {label}."
    if isinstance(widget, forms.Select):
        return f"Select {label}."
    if field.field.required:
        return f"Required. Enter {label}."
    return f"Optional. Enter {label}."


def form_schema(form, *, submit="Save", fixed=None):
    if form is None:
        return None
    fields = []
    for field in form:
        widget = field.field.widget
        kind = "text"
        choices = []
        value = field.value()
        if isinstance(widget, forms.PasswordInput) or field.name == "private_key":
            value = ""
            kind = "password" if isinstance(widget, forms.PasswordInput) else "textarea"
        elif isinstance(widget, forms.CheckboxInput):
            kind = "checkbox"
        elif isinstance(widget, forms.Select):
            kind = "multiple" if widget.allow_multiple_selected else "select"
            for key, label in field.field.choices:
                choices.append({"value": str(key), "label": str(label)})
        elif isinstance(widget, forms.Textarea):
            kind = "textarea"
        elif isinstance(widget, forms.NumberInput):
            kind = "number"
        if isinstance(value, (dict, list)) and kind not in {"multiple"}:
            value = json.dumps(value)
        if kind == "multiple":
            value = [str(item) for item in value or []]
        elif kind == "checkbox":
            value = value is True or value in ("true", "on", "1")
        else:
            value = "" if value is None else str(value)
        fields.append({
            "name": field.html_name, "label": str(field.label), "kind": kind, "value": value,
            "choices": choices, "required": field.field.required, "disabled": field.field.disabled,
            "help": _field_description(field), "errors": list(field.errors),
        })
    return {"fields": fields, "errors": list(form.non_field_errors()), "submit": submit, "fixed": fixed or {}}


def panel_response(title, *, sections=(), rows=(), links=(), extra=None, invalid=False):
    body = {"title": title, "sections": list(filter(None, sections)), "rows": list(rows), "links": list(links)}
    if extra:
        body.update(extra)
    response = JsonResponse(body, status=400 if invalid else 200)
    response["Cache-Control"] = "no-store"
    return response
