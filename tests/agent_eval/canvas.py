from xml.etree import ElementTree

from .graph import read_root


def _cells(xml):
    cells = {}
    for cell in read_root(xml):
        cell_id = cell.get("id")
        if cell.tag != "mxCell" or not cell_id or cell_id in cells:
            raise ValueError("局部修改评测需要保留画布中每个元素的唯一 ID")
        cells[cell_id] = cell
    return cells


def _styles(cell):
    return {
        key: value
        for key, _, value in (item.partition("=") for item in cell.get("style", "").split(";") if item)
    }


def _signature(cell, *, ignore_attrs=(), ignore_styles=()):
    attributes = {key: value for key, value in cell.attrib.items() if key not in (*ignore_attrs, "style")}
    styles = {key: value for key, value in _styles(cell).items() if key not in ignore_styles}
    children = tuple(ElementTree.canonicalize(ElementTree.tostring(child, encoding="unicode"), strip_text=True)
                     for child in cell)
    return attributes, styles, children


def check_canvas_edit(edit, before_xml, after_xml):
    """Check identity, geometry and style on the original cells, separately from graph shape."""
    before, after = _cells(before_xml), _cells(after_xml)
    removed, added = before.keys() - after.keys(), after.keys() - before.keys()
    problems = []
    if removed:
        problems.append("原画布元素被移除：" + ", ".join(sorted(removed)))
    kind = edit["kind"]
    target = edit.get("cellId")
    if kind not in {"rename", "insert", "palette"}:
        raise ValueError(f"未知的画布评测类型：{kind}")
    if kind == "insert":
        inserted = [cell_id for cell_id in added
                    if after[cell_id].get("vertex") == "1" and after[cell_id].get("value") == edit["label"]]
        continuations = [cell_id for cell_id in added if after[cell_id].get("edge") == "1"]
        if len(added) != 2 or len(inserted) != 1 or len(continuations) != 1:
            problems.append("应只新增指定节点和一条续接连线")
        elif target in after:
            edge = after[target]
            continuation = after[continuations[0]]
            if (edge.get("target") != inserted[0] or continuation.get("source") != inserted[0]
                    or continuation.get("target") != before[target].get("target")):
                problems.append("未在指定连线上正确插入并续接新节点")
    elif added:
        problems.append("出现未请求的新元素：" + ", ".join(sorted(added)))

    for cell_id in sorted(before.keys() & after.keys()):
        old, new = before[cell_id], after[cell_id]
        if kind == "insert" and cell_id == target:
            if any(old.get(key) != new.get(key) for key in ("source", "parent", "value", "edge")):
                problems.append("指定连线的起点或分支标签被更改")
            continue
        allowed_attrs = ()
        allowed_styles = {}
        if kind == "rename" and cell_id == target:
            allowed_attrs = ("value",)
            if new.get("value") != edit["label"]:
                problems.append("目标节点未改为指定文字")
        if kind == "palette":
            if old.get("vertex") == "1":
                allowed_styles = edit["nodeStyle"]
            elif old.get("edge") == "1":
                allowed_styles = edit["edgeStyle"]
            styles = _styles(new)
            for key, value in allowed_styles.items():
                if styles.get(key, "").casefold() != value.casefold():
                    problems.append(f"{cell_id} 的 {key} 应为 {value}")
        if _signature(old, ignore_attrs=allowed_attrs, ignore_styles=allowed_styles) != _signature(
            new, ignore_attrs=allowed_attrs, ignore_styles=allowed_styles
        ):
            problems.append(f"元素 {cell_id} 存在超出要求的改动")

    return problems
