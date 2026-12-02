#!/usr/bin/env python3
"""Render the dated BESS explanation as editable SVG, PNG and a four-page PDF.

Inputs are the reviewed local model-audit.json and an existing Chinese font.
This documentation-only helper requires Matplotlib; it never installs software,
executes model code or accesses PLC/network interfaces. It overwrites only its
fixed generated filenames in the selected output directory. Shapes are an
engineering explanation of audited source, not a Simulink rendering or new
runtime/field evidence. Units and limits describe the current model baseline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVIEWED_MODEL_SHA256 = '829e870b793acd9cc83b1605c44e8d8b24caa2d6ddd76fc88f230d2ff63b32ee'
os.environ.setdefault('MPLCONFIGDIR', str(ROOT / '.plcidf/cache/matplotlib'))

import matplotlib
matplotlib.use('Agg')
from matplotlib import pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
from matplotlib.path import Path as PlotPath

W, H = 1800, 1125
C = {'bg': '#f5f7fb', 'ink': '#15324d', 'muted': '#52677e',
     'blue': '#2863b4', 'bluefill': '#edf4ff', 'green': '#087668',
     'greenfill': '#e7f5ee', 'line': '#b9c9d9', 'orange': '#a15c23',
     'orangefill': '#fff4e7', 'purple': '#7353a6', 'purplefill': '#f3eefb'}


class _Page:
    """Use a top-left pixel-like coordinate system and bounded card labels."""

    def __init__(self, font: Path, number: int, title: str, subtitle: str):
        self.font = font
        self.fig, self.ax = plt.subplots(figsize=(18, 11.25), dpi=100)
        self.fig.subplots_adjust(0, 0, 1, 1)
        self.fig.patch.set_facecolor(C['bg'])
        self.ax.set(xlim=(0, W), ylim=(H, 0))
        self.ax.axis('off')
        self.bounds = []
        self.text(60, 30, 'PLC-IDF  /  BESS ADAPTIVE SUPERVISOR', 11, C['blue'])
        self.text(60, 65, title, 28)
        self.text(60, 122, subtitle, 15, C['muted'])
        self.card(1625, 53, 115, 58, f'{number:02d} / 04', [], color='blue',
                  title_size=16, compact=True)
        self.ax.plot([60, 1740], [169, 169], color=C['line'], lw=1)
        self.ax.plot([60, 1740], [1065, 1065], color=C['line'], lw=1)
        self.text(60, 1083, '来源：新 SLX 静态审查、chart23/46/58、既有 ST 与邮箱；2026-12-02',
                  11.5, C['muted'])
        self.text(1740, 1083, '模型配置 / 历史实测 / 目标方案分别标注', 11.5,
                  C['muted'], ha='right')

    def text(self, x, y, value, size=16, color=None, ha='left', bounds=None):
        prop = FontProperties(fname=str(self.font), size=size)
        obj = self.ax.text(x, y, value, fontproperties=prop, color=color or C['ink'],
                           ha=ha, va='top', linespacing=1.35, zorder=5)
        if bounds:
            self.bounds.append((obj, bounds))
        return obj

    def card(self, x, y, w, h, title, lines, *, tag=None, color='blue',
             title_size=19, body_size=15, compact=False, dashed=False):
        fill = C.get(color + 'fill', '#ffffff')
        self.ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle='round,pad=0,rounding_size=15',
            facecolor=fill, edgecolor=C[color], linewidth=2 if color == 'green' else 1.25,
            linestyle=(0, (5, 4)) if dashed else '-', zorder=2))
        area = (x + 18, y + 8, w - 36, h - 16)
        if tag:
            self.text(x + 22, y + 15, tag, 11.5, C[color], bounds=area)
        ty = y + (44 if tag else 17)
        self.text(x + 22, ty, title, title_size, C[color], bounds=area)
        by = ty + (39 if compact else 45)
        for i, value in enumerate(lines):
            self.text(x + 22, by + i * 34, value, body_size, bounds=area)

    def arrow(self, points, label=None, *, color='blue', dashed=False, label_at=None):
        codes = [PlotPath.MOVETO] + [PlotPath.LINETO] * (len(points) - 1)
        path = PlotPath(points, codes)
        self.ax.add_patch(FancyArrowPatch(
            path=path, arrowstyle='-|>', mutation_scale=16, lw=1.9,
            color=C[color], linestyle=(0, (5, 4)) if dashed else '-', zorder=1))
        if label:
            if label_at is None:
                label_at = ((points[0][0] + points[-1][0]) / 2,
                            (points[0][1] + points[-1][1]) / 2 - 24)
            obj = self.text(*label_at, label, 13.2, C[color], ha='center')
            obj.set_bbox({'facecolor': C['bg'], 'edgecolor': 'none', 'pad': 3})

    def validate(self):
        """Reject labels spilling from their cards; this is a layout check only."""
        self.fig.canvas.draw()
        renderer = self.fig.canvas.get_renderer()
        for obj, (x, y, w, h) in self.bounds:
            box = obj.get_window_extent(renderer).transformed(self.ax.transData.inverted())
            # The y axis is reversed; sorted limits retain conventional bounds.
            xs, ys = sorted((box.x0, box.x1)), sorted((box.y0, box.y1))
            if xs[0] < x - 1 or xs[1] > x + w + 1 or ys[0] < y - 1 or ys[1] > y + h + 1:
                raise ValueError(f'label outside card: {obj.get_text()!r}')


def _context(font):
    p = _Page(font, 1, '模型全景：控制策略在闭环中的位置',
              '绿色区域是本项目移植核心；电路、场景、负载和储能等效对象共同构成验证环境。')
    p.card(60, 205, 420, 205, '负载与场景发生器',
           ['基础负载 + 分时 P/Q 扰动', 'chart46：生成扰动，不计算控制指令', '扰动作用在 BUS18 / BUS2'], tag='仿真环境')
    p.card(600, 205, 520, 205, '33 节点电力网络',
           ['电源、线路、节点和负载', '储能功率改变网络运行点', '电气求解基础步长：50 μs'], tag='原电路保留')
    p.card(1240, 205, 500, 205, '网络测量与标幺化',
           ['BUS18 A 相电压 RMS → Vpu', 'BUS1 三相 P/Q → Pline / Qline', 'BUS1 A 相电流 RMS → loading'], tag='测量处理')
    p.card(1240, 575, 500, 270, 'P/Q 监督控制策略',
           ['chart23：7 路业务输入', '在线辨识 + 状态机 + 约束计算', '输出 Pcmd / Qcmd 及诊断', '本项目：提取 → 核对 → ST / PLC'], tag='核心工作范围', color='green')
    p.card(600, 595, 520, 230, '储能等效模型',
           ['chart58：P/Q 一阶跟踪、限幅、SOC', '接收 Pcmd / Qcmd', '反馈 Pess / Qess / SOC'], tag='被控对象的仿真近似')
    p.card(60, 595, 420, 230, '网络功率接口',
           ['Pess / Qess × (−2e6)', '与场景负荷相加并平滑', '驱动外控动态负载接入网络'], tag='信号 → 电力网络')
    p.arrow([(480, 303), (600, 303)], '扰动', label_at=(540, 268))
    p.arrow([(1120, 303), (1240, 303)], 'V / I', label_at=(1180, 268))
    p.arrow([(1490, 410), (1490, 575)], '四路网络量', label_at=(1490, 480))
    p.arrow([(1240, 675), (1120, 675)], 'Pcmd\nQcmd', color='green', label_at=(1180, 630))
    p.arrow([(1120, 780), (1240, 780)], 'SOC\nPess / Qess', label_at=(1180, 755))
    p.arrow([(600, 700), (480, 700)], 'Pess\nQess', label_at=(540, 655))
    p.arrow([(270, 595), (270, 492), (860, 492), (860, 410)],
            '网络注入改变电压、线路功率与电流', label_at=(820, 459))
    p.card(60, 910, 1680, 120, '从模型中移植“决策”，通过被控对象与测量检查调节效果',
           ['Pess / Qess 在本模型中来自储能等效状态；正式设备需要实际功率反馈。静态拓扑不代表原电路已运行验证。'],
           color='green', title_size=21, body_size=15, compact=True)
    return p


def _interface(font):
    p = _Page(font, 2, '核心接口：7 路业务输入，2 路执行候选指令',
              '业务测量、配置、内部状态与诊断分开表达；数值范围和功率基值均属于当前模型基线。')
    p.card(60, 205, 510, 280, '网络量：4 路',
           ['Vpu：BUS18 电压，pu', 'Pline / Qline：BUS1 有功 / 无功，pu',
            'loading：BUS1 电流负载率，比例', '输入是处理后的量，不是原始三相波形'], tag='业务输入 1—4')
    p.card(60, 545, 510, 220, '储能反馈：3 路',
           ['SOC：荷电状态，0…1', 'Pess / Qess：储能反馈功率，pu',
            '模型中来自等效状态；现场应取实际反馈'], tag='业务输入 5—7')
    p.card(680, 205, 470, 98, '配置 p[35]',
           ['阈值、限幅、增益、辨识初值、调用计数'], color='purple',
           title_size=18, body_size=14, compact=True)
    p.card(680, 365, 470, 250, '监督控制核心 / control',
           ['读取 7 路业务输入与内部状态', '更新辨识参数和控制模式', '计算有约束的 P/Q 设定值'],
           tag='chart23 → Python → ST FB', color='green', title_size=20)
    p.card(680, 695, 470, 150, '20 维内部状态 / state',
           ['锚点、计数、辨识系数、锁存与初始化', '模型：stateNext → 延迟；ST：FB 局部变量'],
           color='purple', title_size=18, body_size=13.5, compact=True)
    p.card(1260, 205, 480, 205, '执行候选指令：2 路',
           ['Pcmd：−0.8…+0.8 pu', '正值放电；负值充电', 'Qcmd：0…+0.4 pu，仅正向无功'],
           tag='发给储能 / PCS 的设定', color='green', body_size=15)
    p.card(1260, 470, 480, 235, '模式与辨识诊断',
           ['mode：0 / 1 / 2 / 3', 'sVP / sVQ、kP / kQ', 'confidence：接受样本累计指标',
            '它们用于解释控制，不是额外功率命令'], tag='算法可输出；并非全部已映射到网口', body_size=14.5)
    p.arrow([(570, 350), (625, 350), (625, 425), (680, 425)])
    p.arrow([(570, 640), (625, 640), (625, 555), (680, 555)])
    p.arrow([(915, 303), (915, 365)], color='purple', dashed=True)
    p.arrow([(830, 615), (830, 695)], 'stateNext', color='purple', dashed=True,
            label_at=(780, 646))
    p.arrow([(1015, 695), (1015, 615)], 'state', color='purple', dashed=True,
            label_at=(1070, 646))
    p.arrow([(1150, 425), (1205, 425), (1205, 310), (1260, 310)], color='green')
    p.arrow([(1150, 550), (1260, 550)])
    p.card(60, 905, 1680, 125, '设定值 ≠ 实际功率；算法输出 ≠ 已有通信字段',
           ['P/Q 的模型基值为 2 MW / 2 Mvar。现有输出邮箱仅发布 Pcmd、Qcmd、Mode 与有效性/序号，未发布全部辨识诊断。'],
           color='orange', title_size=21, body_size=14.5, compact=True)
    return p


def _logic(font):
    p = _Page(font, 3, '策略流程：在线辨识 → 状态判断 → P/Q 决策',
              '展示当前核心的有效调用路径；PLC 外围另处理 enable / reset / input-valid、邮箱新鲜度与发布。')
    tops = [
        ('01  状态准备', ['首次设置锚点与初始系数', '后续读取 20 维内部状态', '初始化后继续本次控制']),
        ('02  在线递推辨识', ['窗口：10 次后续有效调用', '差分样本门限 + 指数平滑', '更新 sVP / sVQ / kP / kQ']),
        ('03  固有运行量估计', ['剥离已执行储能的估计影响', '估计固有电压、线路 P/Q', '推导固有负载率与容量目标']),
        ('04  更新控制状态', ['低压进入 / 恢复计数', '过载方向进入 / 退出滞回', '低压优先于过载决策']),
    ]
    xs = [60, 490, 920, 1350]
    for i, (title, lines) in enumerate(tops):
        p.card(xs[i], 205, 390 if i == 3 else 370, 195, title, lines,
               title_size=18, body_size=14, compact=True)
        if i < 3:
            p.arrow([(xs[i] + 370, 303), (xs[i + 1], 303)])
    p.card(450, 480, 900, 105, '先判断低压；无低压时再按过载锁存方向分支',
           ['过载分支还要求 Slimit > EPS；下方为当前模型阈值与允许行为。'],
           color='green', title_size=20, body_size=14, compact=True)
    p.arrow([(1545, 400), (1545, 446), (900, 446), (900, 480)], color='green')
    groups = [
        ('低压有效', '低压分支', ['Q 优先，随后按锁存投入 P', '投入 P 还需 SOC > 0.12',
                               '正向过载时兼顾减载', 'mode = 1'], 'green'),
        ('无低压 · 正向过载锁存', '放电减载', ['Pcmd ≥ 0；Qcmd = 0', '放电还需 SOC > 0.12',
                                              '允许时 mode = 2', 'SOC 阻断时可输出 mode = 0'], 'blue'),
        ('无低压 · 反向过载锁存', '充电减载', ['Pcmd ≤ 0；Qcmd = 0', '充电还需 SOC < 0.88',
                                              '允许时 mode = 3', 'SOC 阻断时可输出 mode = 0'], 'blue'),
        ('无低压 · 无可执行过载分支', '零功率命令', ['Pcmd = 0', 'Qcmd = 0', 'mode = 0',
                                                   'mode = 0 不单独证明电网正常'], 'orange'),
    ]
    for i, (tag, title, lines, color) in enumerate(groups):
        width = 390 if i == 3 else 370
        p.card(xs[i], 680, width, 255, title, lines, tag=tag,
               color=color, title_size=20, body_size=14)
        p.arrow([(900, 585), (900, 630), (xs[i] + width / 2, 630),
                 (xs[i] + width / 2, 680)], color='green')
    p.text(60, 985, '每次有效调用回写状态并发布输出。Q 饱和计数不满足时减 1，恢复计数则清零；两者不能合称“连续 10 次”。',
           15, C['muted'])
    return p


def _roadmap(font):
    p = _Page(font, 4, '技术路线：从模型控制策略到现场 PLC 闭环',
              '迁移范围聚焦监督控制；本地逻辑、已有台架成绩与正式现场验收分别建立证据。')
    stages = [
        ('01 / 静态已完成', '模型来源拆分', ['函数 / 参数 / 连线', '保留原电气网络', '区分策略与仿真对象'], 'blue'),
        ('02 / 基线已核对', '策略与接口固化', ['7 输入 / 2 功率命令', '20 状态 / 35 配置', 'Python 与 ST 对照'], 'green'),
        ('03 / 本地已验证', '实际 ST 编译执行', ['MatIEC → C → GCC', '3128 扫描差分对比', '不是 Easy521 固件'], 'blue'),
        ('04 / 12-01 历史', '目标应用构建下装', ['WSL 原生应用构建', 'USB 下装 / 独立读回', '仅既有机型与 profile'], 'purple'),
        ('05 / 12-01 历史', '网口策略功能闭环', ['PC 生成合成测量', '真实 PLC 计算反馈', '不等于物理仿真机'], 'purple'),
        ('06 / 待现场验收', '正式设备闭环', ['核对接口 / 方向 / 能力', '采集独立实际反馈', '实测链路时延与效果'], 'orange'),
    ]
    for i, (tag, title, lines, color) in enumerate(stages):
        x = 60 + i * 285
        p.card(x, 230, 255, 245, title, lines, tag=tag, color=color,
               title_size=16, body_size=13.3, dashed=i == 5)
        if i < 5:
            p.arrow([(x + 255, 355), (x + 285, 355)], dashed=i == 2 or i == 4)
    p.text(60, 525, '目标部署运行职责：测量与物理对象在现场，监督控制策略运行在 PLC', 21)
    boxes = [
        (60, 350, '现场采集与换算', ['电压、线路 P/Q、负载率', 'SOC 与实际 Pess / Qess', '单位、方向、质量与源时间'], 'blue'),
        (500, 370, 'Easy521 监督控制', ['完整快照 → 周期策略', '许可、新鲜度、P/Q 发布', '5 ms 是现有配置目标'], 'green'),
        (960, 350, '储能 / PCS / BMS', ['接收 P/Q 并实际执行', '设备内环、保护、独立超时', '反馈实际功率与运行状态'], 'blue'),
        (1400, 340, '馈线与负载', ['储能改变网络功率分布', '形成电压和线路量变化', '用独立测量检查效果'], 'blue'),
    ]
    for x, width, title, lines, color in boxes:
        p.card(x, 650, width, 215, title, lines, tag='目标方案 · 待现场验证',
               color=color, title_size=18, body_size=13.3, dashed=True)
    p.arrow([(410, 755), (500, 755)], '7 路输入', label_at=(455, 714))
    p.arrow([(870, 755), (960, 755)], 'P / Q', color='green', label_at=(915, 714))
    p.arrow([(1310, 755), (1400, 755)], '实际功率', label_at=(1355, 714))
    p.arrow([(1570, 865), (1570, 950), (235, 950), (235, 865)])
    p.arrow([(1135, 865), (1135, 950)], color='blue')
    p.text(330, 976, '反馈同时覆盖网络测量与储能实际功率；接收指令、实际执行、达到调节目标分别确认。',
           15, C['muted'])
    return p


def main() -> int:
    """Render four reviewed diagrams locally; return 0 or raise on bad layout.

    --output-dir selects generated documentation artifacts; --font is an existing
    CJK font path. Side effects are local files and Matplotlib font-cache entries.
    No source model, runtime program, deployment or target state is changed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path,
                        default=ROOT / 'docs/architecture/assets/bess-control-2026-12-02')
    parser.add_argument('--font', type=Path)
    args = parser.parse_args()
    candidates = [args.font] if args.font else [
        Path('/home/zss/.local/share/fonts/first-set-poster/NotoSC.ttf'),
        Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc')]
    font = next((f for f in candidates if f is not None and f.is_file()), None)
    if font is None:
        parser.error('provide an existing CJK font with --font; no installation is performed')
    fontManager.addfont(str(font))
    matplotlib.rcParams.update({'svg.fonttype': 'none', 'pdf.fonttype': 42,
                                'svg.hashsalt': 'plcidf-bess-control-2026-12-02'})
    audit_path = ROOT / 'projects/bess_supervisor/model-audit.json'
    audit = json.loads(audit_path.read_text())
    if (audit['controller']['measurement_inputs'] !=
            ['Vpu', 'Pline', 'Qline', 'loading', 'SOC', 'Pess', 'Qess']
            or len(audit['controller']['parameter_vector']) != 35
            or len(audit['controller']['state_names_in_order']) != 20):
        raise ValueError('audit changed; review dated diagram content before rendering')
    source = audit['authoritative_source']
    if (source['sha256'] != REVIEWED_MODEL_SHA256 or
            hashlib.sha256((ROOT / source['path']).read_bytes()).hexdigest() != REVIEWED_MODEL_SHA256):
        raise ValueError('model identity differs from the reviewed baseline')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    pages = [('01-model-context', _context), ('02-controller-interface', _interface),
             ('03-control-flow', _logic), ('04-technical-roadmap', _roadmap)]
    with PdfPages(args.output_dir / 'bess-control-technical-diagrams.pdf',
                  metadata={'Title': 'BESS 控制策略技术框图与路线',
                            'Subject': 'Reviewed static model and controller explanation; not field acceptance',
                            'Author': 'PLC-IDF'}) as pdf:
        for name, build in pages:
            page = build(font)
            page.validate()
            page.fig.savefig(args.output_dir / f'{name}.svg',
                             metadata={'Date': '2026-12-02', 'Description': 'Static audited BESS control explanation'})
            page.fig.savefig(args.output_dir / f'{name}.png', dpi=120)
            pdf.savefig(page.fig)
            plt.close(page.fig)
    generated = [args.output_dir / f'{name}.{suffix}'
                 for name, _ in pages for suffix in ('svg', 'png')]
    generated.append(args.output_dir / 'bess-control-technical-diagrams.pdf')
    manifest = {
        'schema': 'plcidf.bess-technical-diagrams.v1',
        'review_date': '2026-12-02',
        'source_model': {'path': source['path'], 'sha256': source['sha256']},
        'source_audit': {'path': str(audit_path.relative_to(ROOT)),
                         'sha256': hashlib.sha256(audit_path.read_bytes()).hexdigest()},
        'generator': {'path': str(Path(__file__).resolve().relative_to(ROOT)),
                      'sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
        'pages': len(pages),
        'interpretation': 'audited source explanation; dated hardware evidence and field design are separately labelled',
        'matlab_or_model_executed': False,
        'device_access': False,
        'files': [{'path': f.name, 'bytes': f.stat().st_size,
                   'sha256': hashlib.sha256(f.read_bytes()).hexdigest()} for f in generated],
    }
    (args.output_dir / 'diagram-manifest.json').write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'output_dir': str(args.output_dir), 'pages': len(pages),
                      'formats': ['svg', 'png', 'pdf'], 'model_sha256': source['sha256'],
                      'model_executed': False, 'device_access': False}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
