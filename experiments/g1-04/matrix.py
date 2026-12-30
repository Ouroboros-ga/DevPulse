"""Only fixed labels, validated hashes and aggregate numbers enter the public Markdown."""
from audit import MODES
from score import FIELDS

ROUTES = {"cwd": "仅目录", "argv": "仅入口", "joint": "组合", "baseline": "关闭候选"}
ROUTES.update(strict="严格增强", links="入口关系")
LABELS = dict(zip(FIELDS, ("工作目录", "脚本入口", "项目", "仓库", "工作树", "观测时分支", "已加载版本")))
NAMES = dict(
    parallel="三树并行", cross_tree="同仓跨树", cross_repo="同分支跨仓", sibling="同树跨应用",
    plain_swap="联接换成旧真目录", noisy_cross="跨树且生成无关文件", nested_cross="跨树嵌套",
    nested="嵌套应用", loose="非 Git", broken_gitfile="损坏 gitfile", relative="相对入口",
    moved_relative="相对入口换目录", moved_absolute="绝对入口换目录", deny_cwd="拒绝读取目录",
    deny_relative="拒绝读取且相对", deny_query="拒绝有限查询", module_eval="模块或求值",
    decoy="尾随诱饵路径", from_root="从仓库根启动", retarget="联接改指", external="树外脚本",
    submodule="子模块", switch="切分支并改代码", detached="分离 HEAD", locked_head="HEAD 独占",
)
BATCHES = ("三树并行", "跨项目冲突", "嵌套与无有效 Git", "相对与换目录", "访问限制",
           "启动参数", "联接、树外与子模块", "HEAD 变化或独占")


def percent(rate):
    return "—" if rate is None else f"{rate:.2%}"


def row(title, mode, stats):
    rates = stats["rates"]
    n = stats["negative"]
    return ("| " + " | ".join(map(str, (
        title, ROUTES[mode], stats["n"], stats["valid"],
        f'{stats["correct"]}/{stats["confirmed"]}', percent(rates["accuracy"]),
        percent(rates["coverage"]), f'{stats["wrong"]} · {percent(rates["wrong_link"])}',
        f'{stats["candidate_hits"]}/{stats["candidate"]}', stats["unknown"], stats["missing"],
        stats["duplicate"], stats["no_truth"], stats["not_applicable"], stats["inapplicable_truth"],
        f'{stats["false_positive"]}/{n.get("candidate", 0)}/{n.get("unknown", 0)}'
    ))) + " |")


def cost_row(title, mode, data, child=False):
    def fmt(key, divisor=1):
        return f'{data[key]["median"] / divisor:,.3f}'

    peak = "peak_bytes" if child else "sample_peak_bytes"
    return (f'| {title} | {ROUTES[mode]} | {fmt("cpu_ms")} | {fmt("rss_bytes", 2**20)} | '
            f'{fmt(peak, 2**20)} | {data["write_bytes"]["median"]:,.1f} | '
            f'{fmt("elapsed_ms")} | {data["elapsed_ms"]["p95"]:.3f} |')


def render(summary):
    follow = "original" in summary
    modes = tuple(summary["all"])
    lines = [
        "# G1-04 · 逐场景脱敏统计", "",
        f'{summary["rounds"]} 轮，{summary["instances"]} 个不同目标，{summary["queries"]} 次候选查询。'
        "每个目标分别交给三条路线，不能把三条路线的样本量相加。详见[结论](RESULTS.md)和[复现方法](README.md)。",
        "", f'候选 SHA-256 为 `{summary["candidate_sha256"]}`。', "",
        "## 读表", "",
        "- 有效指该字段有适用真值的对象。正确率为正确确认数除以全部确认数，覆盖率为全部确认数除以有效数。错误关联率为错误确认数除以有效数。",
        "- 确认栏列正确数/确认数，误关联栏列错误数与错误关联率，候选栏列包含正确值的对象数/候选对象数。候选不算确认。分支确认还须确认正确工作树。",
        "- 未知、漏采、重复、无真值、答不适用及真值不适用分列。无有效对象时覆盖率和错误关联率为 —，无确认时正确率为 —。零次候选写 0/0，不计算命中率。",
        "- 末列专看真值不适用的样本，依次为错误确认、给出候选、未知的数量。非 Git、无效 gitfile 与树外脚本不参与正向仓库、工作树和分支分母。",
        "- Node 和 Python 分组与下方各场景是同一组目标的两种切分。分离 HEAD 的正确判断为分离状态与当时对象 ID。", "",
        "## 工作树反查", "",
        "按工作树与运行实例的唯一组合计数。一个实例可能引用两棵不同的树，须逐条核实。"
        "命中按实际入口所属树判定，未命中的引用仍可能正确描述当前目录。", "",
        "| 路线 | 正确确认/确认引用 | 候选命中/候选引用 | 待排除的候选引用 |",
        "| --- | ---: | ---: | ---: |",
    ]
    if follow:
        lines[0] = "# G1-04 · 覆盖率复验逐场景统计"
        lines[2] = lines[2].replace("RESULTS.md", "FOLLOWUP.md")
        lines.insert(3, "原场景与新增挑战分开统计。入口关系列仅评估实际入口所在位置，"
                        "进程归属以同时保留的严格增强判断为准。")
    for mode, refs in summary["reverse"].items():
        lines.append(f'| {ROUTES[mode]} | {refs["confirmed_hits"]}/{refs["confirmed_refs"]} | '
                     f'{refs["candidate_hits"]}/{refs["candidate_refs"]} | '
                     f'{refs["candidate_refs"] - refs["candidate_hits"]} |')
    lines.extend(["", "## 六实例配对开销", "",
        "时间单位为毫秒，工作集为 MiB，写入为字节。除 P95 外均取中位数，增量先按批次相减。"
        "前两类为控制器和六个目标的合计，启用时含候选。单独 CLI 峰值来自进程计数器，合计峰值为同步采样最大值。", "",
        "| 窗口 | 路线 | CPU | 工作集 | 峰值 | 写入 | 耗时 | 耗时 P95 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for mode, data in summary["cost"].items():
        lines.append(cost_row(f'全部 {data["count"]} 批', mode, data["whole"]))
    for mode in modes:
        data = summary["cost"][mode]
        lines.append(cost_row("配对增量", mode, data["delta"]))
        lines.append(cost_row("单独 CLI", mode, data["child"], True))
    batches = BATCHES[:7] + ("新增挑战",) + BATCHES[7:] if follow else BATCHES
    for batch, values in zip(batches, summary["by_batch"]):
        for mode, data in values.items():
            lines.append(cost_row(batch, mode, data["whole"]))
    for field, label in LABELS.items():
        lines.extend(["", "## " + label, "",
                      "| 场景 | 路线 | 样本 | 有效 | 确认 | 正确率 | 覆盖率 | 误关联 | 候选 | 未知 | 漏采 | 重复 | 无真值 | 答不适用 | 真值不适用 | 误报/候/未知 |",
                      "| --- | --- |" + " ---: |" * 14])
        groups = [("全部", summary["all"]), ("Node", summary["runtimes"]["node"]),
                  ("Python", summary["runtimes"]["python"])]
        if follow:
            groups.extend((("原场景", summary["original"]), ("新增挑战", summary["challenge"])))
        groups.extend((NAMES[k], v) for k, v in summary["cases"].items())
        for title, values in groups:
            for mode in modes:
                lines.append(row(title, mode, values[mode][field]))
    return "\n".join(lines) + "\n"
