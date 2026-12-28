"""从调度实际加载的参数生成中文台账。在仓库根目录运行 PYTHONPATH=backend python scripts/export_grid_corridors.py。"""
import csv
import json
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from app.grid import annual, corridor_history, topology
from app.grid.dispatch import DispatchParams
from app.grid.transmission import baseline, normal_capacity


def export(dest: Path) -> None:
    book = json.loads(Path(topology.__file__).with_name("corridor_reference.json").read_text(encoding="utf-8"))
    params = DispatchParams()
    counts = Counter(edge.basis for edge in topology.GRID_CORRIDORS)
    sources = book["sources"]
    lines = [
        "# 全国输电通道核查台账",
        "",
        f"核查日期 {book['reviewed']}。共 {sum(counts.values())} 条模型通道，含省内断面、多工程合并通道和等值联络。"
        + "、".join(f"{k} {v} 条" for k, v in counts.items()) + f"。共引用 {len(sources)} 份公开资料。",
        "",
        "所有功率均为 MW。旧值和基准均按表内正向。正反向限额是没有分时资料时的推演值。"
        "工程额定容量不代表当小时可用能力。点击资料编号可查看原文，发布日期和标题见文末。",
        "",
        "- **正向调节段**仅对已有同方向功率记录的通道开放。表中正向模型限额含调节段，常态限额、调节上限及来源见核查说明。",
        "- **公开容量与工程合计**取公开设计、额定或输送能力。合计值未验证能否同时送满。限额待核项目按零限额起算。",
        "- **参考估算**采用同组容量差额、近似满功率记录、同类工程或建设期目标。具体推算见每行。",
        "- **断面估算与通道估算**沿用可追溯的历史模型基准。来源只证明相关工程、区域网架或背景，不能证明表中估值。"
        "不按电压、变压器容量、全省送电规模或某次支援计划直接换算单条线路限额。",
        f"- **未核参数**沿用 {book['legacy']} 相邻等值断面可能共享网架，禁止把全表容量加总当作全国可传输功率。",
        "",
        "[下载 CSV 表格](grid-corridors.csv) · [运行资料、模型和验证方法](grid-panorama.md) · [调度参数原表](../backend/app/grid/corridor_reference.json)",
        "",
        "| 序号 | 通道 | 容量依据 | 旧值 | 基准 | 正向限额 | 反向限额 | 核查及估算说明 | 资料 |",
        "|---:|---|---|---:|---:|---:|---:|---|---|",
    ]
    report = annual.read_report(annual.DEFAULT)
    refs = annual.references(report)
    annual_rows = []
    benchmarks = []
    dest.mkdir(exist_ok=True, parents=True)
    history = corridor_history.public_references(date.fromisoformat(book["reviewed"]))
    with (dest / "grid-corridor-history.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["通道标识", "通道", "校准方式", "统计期", "对应系统", "历史平均功率MW", "电量来源", "容量依据"])
        for edge in topology.GRID_CORRIDORS:
            cid = edge.corridor_id
            ref = history.get(cid)
            if ref:
                period = str(ref.year)
                if ref.end:
                    period = book["corridors"][cid]["energy_reference"]["start"] + " 至 " + ref.end
                evidence = [ref.kind, period, ref.systems, round(ref.mw, 2), ref.source]
            else:
                status = "限额待核" if edge.pending else "无同口径实绩"
                if cid == "ac_fj_gd":
                    status = "正文与附表冲突，待核"
                evidence = [status, "", "", "", ""]
            writer.writerow([cid, edge.name, *evidence, edge.basis])
    with (dest / "grid-corridors.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(["编号", "通道标识", "通道", "正向起点", "正向终点", "类别", "容量依据", "限额待核",
                         "旧正向基准MW", "正向基准MW", "反向基准MW", "正向模型限额MW", "反向模型限额MW",
                         "模型线损率%", "最低送电比例", "爬坡比例", "核查说明", "核查日期", "历史参数依据",
                         "能源局检索词", "生态环境部检索词", "参考资料及链接", "公告监测词", "年报系统", "年报年份", "年输送电量TWh", "年报PDF页码"])
        for i, edge in enumerate(topology.GRID_CORRIDORS, 1):
            raw = book["corridors"][edge.corridor_id]
            fwd, rev = baseline(edge, params)
            note = edge.note
            if edge.observed_forward_mw:
                note += f" 正向常态 {normal_capacity(edge, params)[0]:g} MW，历史记录支持的调节上限 {fwd:g} MW。"
            start, end = (topology.GRID_NODE_BY_ID[n] for n in (edge.from_node, edge.to_node))
            kind = "省内断面" if start.province == end.province else "省间通道"
            citations = [f"{k} {sources[k]['date']} {sources[k]['title']} {sources[k]['url']}" for k in edge.sources]
            systems = raw.get("annual_systems", [])
            names = "、".join(systems)
            ref = refs.get(edge.corridor_id)
            pages = sorted({report["systems"][s]["page"] for s in systems})
            if ref:
                links = " ".join(f"[{p}]({report['pdf']}#page={p})" for p in pages)
                annual_rows.append(f"| {edge.name} | {names} | {ref['mw']} | {ref['twh']:.3f} | {links} |")
            writer.writerow([i, edge.corridor_id, edge.name, start.name, end.name, kind, edge.basis,
                             "是" if edge.pending else "否", edge.previous_mw, edge.cap_mw, edge.rev_cap_mw,
                             round(fwd, 2), round(rev, 2), round(edge.loss_rate * 100, 3), edge.min_flow_ratio,
                             edge.ramp_ratio_per_h, note, book["reviewed"], book["legacy"], *raw["search"], " ｜ ".join(citations),
                             "、".join(raw.get("watch", [])), names, report["year"] if ref else "",
                             ref["twh"] if ref else "", "、".join(map(str, pages))])
            links = " ".join(f"[{k}]({sources[k]['url']})" for k in edge.sources)
            label = edge.basis + (" · 限额待核" if edge.pending else "")
            lines.append(f"| {i} | {edge.name} | {label} | {edge.previous_mw:g} | {edge.cap_mw:g} | "
                         f"{fwd:g} | {rev:g} | {note} | {links} |")
            if ref := raw.get("energy_reference"):
                hours = ((date.fromisoformat(ref["end"]) - date.fromisoformat(ref["start"])).days + 1) * 24
                avg = ref["twh"] * 1e6 / hours
                benchmarks.append(f"| {edge.name} | {ref['start']} 至 {ref['end']} | {ref['twh']} | {avg:.0f} | "
                                  f"{fwd:g} | [{ref['source']}]({sources[ref['source']]['url']}) |")
    lines.extend(["", f"## {report['year']} 年直流系统核对", "",
                  f"[国家能源局和中电联年报]({report['url']})中的总输送电量按亿千瓦时除以 10 转成 TWh。"
                  "两项工程按系统相加，双向工程不把总量折作净送出。页码按 PDF 文件顺序。",
                  "", "| 通道 | 年报系统 | 额定容量 MW | 总输送电量 TWh | 原文页码 |",
                  "|---|---|---:|---:|---|", *annual_rows,
                  "", "## 输送电量交叉核查", "",
                  "以整段外送电量除以自然小时数，检查默认限额能否容纳历史平均外送。该均值不能代替小时限额或预测误差。",
                  "", "| 通道 | 统计区间 | 外送电量 TWh | 平均功率 MW | 默认正向限额 MW | 资料 |",
                  "|---|---|---:|---:|---:|---|", *benchmarks,
                  "", "## 公开资料索引", "", "| 编号 | 发布日期 | 发布站点 | 文件或报道 |", "|---|---|---|---|"])
    for k, s in sources.items():
        lines.append(f"| {k} | {s['date']} | {urlparse(s['url']).hostname} | [{s['title']}]({s['url']}) |")
    (dest / "grid-corridors.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    export(Path(__file__).resolve().parents[1] / "docs")
