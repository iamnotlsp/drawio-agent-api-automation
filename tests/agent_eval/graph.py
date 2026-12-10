import html
import re
from xml.etree import ElementTree


def _label(value):
    return " ".join(re.sub(r"<[^>]*>", " ", html.unescape(value or "")).split())


def read_root(xml):
    try:
        document = ElementTree.fromstring(xml)
    except (ElementTree.ParseError, TypeError) as exc:
        raise ValueError("返回内容不是可解析的 draw.io XML") from exc

    roots = ([document.find("root")] if document.tag == "mxGraphModel"
             else document.findall("./diagram/mxGraphModel/root") if document.tag == "mxfile"
             else [])
    if len(roots) != 1 or roots[0] is None:
        raise ValueError("评测需要一页未压缩的 draw.io 画布")
    return roots[0]


def parse_graph(xml):
    """Read one uncompressed draw.io page without depending on layout or generated IDs."""
    cells = []
    for item in read_root(xml):
        cell = item if item.tag == "mxCell" else item.find("mxCell")
        if cell is None:
            continue
        cells.append((item.get("id") or cell.get("id"), cell, _label(item.get("label") or cell.get("value"))))

    edge_ids = {cell_id for cell_id, cell, _ in cells if cell_id and cell.get("edge") == "1"}
    edge_labels = {}
    nodes = {}
    for cell_id, cell, label in cells:
        if cell.get("vertex") == "1":
            if cell.get("parent") in edge_ids:
                if label:
                    edge_labels.setdefault(cell.get("parent"), []).append(label)
                continue
            if not cell_id or cell_id in nodes:
                raise ValueError("图中节点缺少唯一标识")
            nodes[cell_id] = label

    edges = [
        (cell.get("source"), cell.get("target"), label or " ".join(edge_labels.get(cell_id, [])))
        for cell_id, cell, label in cells if cell.get("edge") == "1"
    ]

    if not nodes:
        raise ValueError("图中没有可编辑的节点")
    if any(source not in nodes or target not in nodes for source, target, _ in edges):
        raise ValueError("图中有连线没有连接到节点")

    return {
        "nodes": list(nodes.values()),
        "edges": [
            {"id": f"E{index}", "source": nodes[source], "target": nodes[target], "label": label}
            for index, (source, target, label) in enumerate(edges, 1)
        ],
    }


def check_structure(case, graph):
    missing_nodes = [name for name in case["nodes"] if name not in graph["nodes"]]
    missing_edges, evidence = [], []
    for required in case["edges"]:
        matched = next((edge for edge in graph["edges"]
                        if edge["source"] == required["source"] and edge["target"] == required["target"]
                        and ("label" not in required or edge["label"] == required["label"])), None)
        if matched:
            evidence.append(matched["id"])
        else:
            branch = f'{required["label"]} → ' if required.get("label") else ""
            missing_edges.append(f'{required["source"]} → {branch}{required["target"]}')
            evidence.append(required["id"])

    problems = [f"缺少节点：{name}" for name in missing_nodes]
    problems.extend(f"缺少连线：{edge}" for edge in missing_edges)
    return {
        "status": "fail" if problems else "pass",
        "reason": "；".join(problems) if problems else "所需节点、分支标签和连线方向均匹配",
        "evidence": evidence,
    }
