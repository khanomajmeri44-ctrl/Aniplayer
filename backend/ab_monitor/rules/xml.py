from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any


class _UntrustedTreeBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        # Parser callbacks see declarations after decoding and before expanding
        # entities, including UTF-16 input and declarations beyond any prefix.
        raise ValueError("unsupported XML: DTD declarations are not allowed")


def parse_untrusted_xml(data: Any) -> ET.Element:
    """ET.fromstring for untrusted content, rejecting any DTD outright.

    expat already refuses external entities; the remaining risk is internal
    entity expansion (billion laughs). Real-world anime feeds never carry a
    DTD, so rejecting instead of leniently stripping is fail-closed and cheap.
    """
    text = data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
    # ASCII XML declaration tokens in UTF-16/32 bytes are NUL-separated.
    # Check before parsing, including malformed documents that the RSS parser
    # might otherwise recover item-by-item after an earlier ParseError.
    declarations = text.replace("\x00", "")
    if "<!DOCTYPE" in declarations or "<!ENTITY" in declarations:
        raise ValueError("unsupported XML: DTD declarations are not allowed")
    return ET.fromstring(text if isinstance(data, str) else data, parser=ET.XMLParser(target=_UntrustedTreeBuilder()))


def xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def xml_child_text(element: ET.Element, name: str) -> str:
    for child in list(element):
        if xml_local_name(child.tag) == name:
            return (child.text or "").strip()
    return ""


def xml_child_attr(element: ET.Element, name: str, attr_name: str) -> str:
    for child in list(element):
        if xml_local_name(child.tag) == name:
            return (child.attrib.get(attr_name) or "").strip()
    return ""
