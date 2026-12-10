# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender translation helpers for strings that Blender does not translate by itself.

Blender translates RNA/operator names from the registered dictionary automatically,
but plain `text=` values passed from Python (buttons, labels, menus) and report
messages must go through pgettext_iface / pgettext_rpt explicitly.
"""
import re

from bpy.app.translations import pgettext_iface as T, pgettext_rpt as R

__all__ = ('T', 'R', 'NT', 'TD')

_NUM = re.compile(r'(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)(?![A-Za-z0-9_])')


def NT(text):
    """translate a UI string containing a number by looking up its "{n}" template.

    Blender's dictionary only does exact msgid matches. Templates such as
    ("*", "Sliders edit {n} group") -> "滑块编辑 {n} 个组" let one entry cover
    every number; strings with no template in the dictionary stay unchanged.
    """
    key = _NUM.sub('{n}', text)
    if key == text:
        return T(text)
    translated = T(key)
    if translated == key:
        return text
    numbers = iter(_NUM.findall(text))
    return re.sub(r'\{n\}', lambda _m: next(numbers, '{n}'), translated)


def TD(value):
    """translate an operator `description()` return value; pass None / non-str through."""
    return T(value) if isinstance(value, str) else value
