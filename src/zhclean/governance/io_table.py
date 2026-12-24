"""统一表格 I/O、字节级 SHA-256 哈希与内置合成脱敏药企演示样例。

F: 支持 CSV / JSONL（宽表对象 & 窄表检测）/ 可选 XLSX 读入，字节级 SHA-256，以及 100% 合成脱敏药企临床/批记录样例
R: governance/profiler.py、governance/engine.py、cli.py、mcp_server.py
A: load_tabular(path_or_stream, fmt=...) -> TabularData；get_pharma_demo_table() -> TabularData
S: 不落盘修改源文件；内置演示样例 100% 合成脱敏、零真实 PII
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from ..rules.idcard import _check_digit

NARROW_KNOWN_KEYS = frozenset({"id", "field", "value", "_before", "_group", "normalized", "confidence", "split"})


@dataclass
class TabularData:
    """统一内存表结构。"""

    header: list[str]
    rows: list[list[str]]
    fmt: str
    source_name: str
    raw_bytes: bytes
    sha256: str
    is_narrow_jsonl: bool = False
    narrow_rows: list[dict] | None = None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def render_csv_text(header: list[str], rows: list[list[str]]) -> str:
    """与 cli._write_csv 完全一致的确定性 CSV 渲染（utf-8 + LF）。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    if header:
        writer.writerow(header)
    writer.writerows(rows)
    return buf.getvalue()


def _detect_format(path: str | Path | None, fmt: str | None, text_hint: str | None = None) -> str:
    if fmt:
        f = fmt.lower().lstrip(".")
        if f in ("csv", "jsonl", "xlsx"):
            return f
        raise ValueError(f"不支持的数据格式：{fmt!r}（仅支持 csv / jsonl / xlsx）")
    if path is not None and str(path) != "-":
        suffix = Path(path).suffix.lower().lstrip(".")
        if suffix in ("csv", "jsonl", "xlsx"):
            return suffix
    if text_hint is not None:
        for line in text_hint.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("{"):
                return "jsonl"
            return "csv"
    return "csv"


def _parse_csv(text: str, raw_bytes: bytes, source_name: str) -> TabularData:
    reader = csv.reader(io.StringIO(text))
    table = [row for row in reader if any(cell.strip() for cell in row)]
    header = table[0] if table else []
    rows = table[1:] if len(table) > 1 else []
    return TabularData(
        header=header,
        rows=rows,
        fmt="csv",
        source_name=source_name,
        raw_bytes=raw_bytes,
        sha256=sha256_bytes(raw_bytes),
    )


def _parse_jsonl(text: str, raw_bytes: bytes, source_name: str) -> TabularData:
    objs: list[dict] = []
    for no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{source_name} 第 {no} 行不是合法 JSON：{e.msg}（列 {e.colno}）") from None
        if not isinstance(obj, dict):
            raise ValueError(f"{source_name} 第 {no} 行须是 JSON 对象，收到 {type(obj).__name__}")
        objs.append(obj)

    if not objs:
        return TabularData(
            header=[],
            rows=[],
            fmt="jsonl",
            source_name=source_name,
            raw_bytes=raw_bytes,
            sha256=sha256_bytes(raw_bytes),
        )

    is_narrow = all(
        "field" in o and "value" in o and set(o.keys()) <= NARROW_KNOWN_KEYS
        for o in objs
    )

    header: list[str] = []
    seen: set[str] = set()
    for o in objs:
        for k in o.keys():
            if k not in seen:
                seen.add(k)
                header.append(k)

    rows: list[list[str]] = []
    for o in objs:
        rows.append(["" if o.get(h) is None else str(o.get(h)) for h in header])

    return TabularData(
        header=header,
        rows=rows,
        fmt="jsonl",
        source_name=source_name,
        raw_bytes=raw_bytes,
        sha256=sha256_bytes(raw_bytes),
        is_narrow_jsonl=is_narrow,
        narrow_rows=objs if is_narrow else None,
    )


def _parse_xlsx_bytes(raw_bytes: bytes, source_name: str) -> TabularData:
    try:
        import openpyxl  # type: ignore[import-not-found]
    except ImportError as e:
        raise RuntimeError(
            "读取 .xlsx 文件需要可选依赖 openpyxl，请先安装：uv sync --extra xlsx 或 pip install 'zhclean[xlsx]'"
        ) from e

    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        ws = wb.active
        all_rows: list[list[str]] = []
        for raw_row in ws.iter_rows(values_only=True):
            row = ["" if v is None else str(v) for v in raw_row]
            if any(cell.strip() for cell in row):
                all_rows.append(row)
    finally:
        wb.close()

    header = all_rows[0] if all_rows else []
    rows = all_rows[1:] if len(all_rows) > 1 else []
    return TabularData(
        header=header,
        rows=rows,
        fmt="xlsx",
        source_name=source_name,
        raw_bytes=raw_bytes,
        sha256=sha256_bytes(raw_bytes),
    )


def load_tabular(
    path: str | Path | None = None,
    *,
    content: str | None = None,
    fmt: str | None = None,
    stdin: TextIO | None = None,
    source_name: str | None = None,
) -> TabularData:
    """从文件路径、文本内容或 stdin 加载表格数据。"""
    if content is not None:
        raw_bytes = content.encode("utf-8")
        detected = _detect_format(path, fmt, text_hint=content)
        name = source_name or (str(path) if path else "<content>")
        if detected == "xlsx":
            raise ValueError("xlsx 为二进制格式，不支持直接以文本 content 传入，请提供文件路径")
        text = content.lstrip("\ufeff")
        return _parse_jsonl(text, raw_bytes, name) if detected == "jsonl" else _parse_csv(text, raw_bytes, name)

    if path is None or str(path) == "-":
        if stdin is None:
            raise ValueError("未提供输入路径或内容")
        buf = getattr(stdin, "buffer", None)
        if buf is not None:
            raw_bytes = buf.read()
            text = raw_bytes.decode("utf-8-sig")
        else:
            text = stdin.read()
            raw_bytes = text.encode("utf-8")
        detected = _detect_format(None, fmt, text_hint=text)
        name = source_name or "<stdin>"
        return _parse_jsonl(text, raw_bytes, name) if detected == "jsonl" else _parse_csv(text, raw_bytes, name)

    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"输入文件不存在：{path}")
    raw_bytes = p.read_bytes()
    detected = _detect_format(p, fmt)
    name = source_name or str(p)
    if detected == "xlsx":
        return _parse_xlsx_bytes(raw_bytes, name)
    text = raw_bytes.decode("utf-8-sig")
    return _parse_jsonl(text, raw_bytes, name) if detected == "jsonl" else _parse_csv(text, raw_bytes, name)


# ============================================================ 内置 100% 合成脱敏药企样例

def _synth_id(prefix17: str) -> str:
    """生成数学校验合法的 100% 合成身份证号（仅用于离线演示，非真实个人数据）。"""
    return prefix17 + _check_digit(prefix17)


def _bad_synth_id(prefix17: str) -> str:
    """生成数学校验必然失败的合成身份证号（用于红灯演示）。"""
    good = _check_digit(prefix17)
    wrong = "0" if good != "0" else "1"
    return prefix17 + wrong


PHARMA_DEMO_HEADER: list[str] = [
    "subject_id",
    "batch_no",
    "dosage",
    "sop_version",
    "person",
    "phone",
    "idcard",
    "email",
    "company",
    "address",
    "manufacture_date",
    "expiry_date",
]

# 100% 合成脱敏临床试验 / GMP 批记录脏数据样例（16 行 × 12 列）
# 刻意覆盖：
# - 绿（规范记录）：行 1~4
# - 黄（pharma_gxp 阈值>=0.95 拦截的格式清洗建议 + 严监管字段 flag_only 建议）：行 5~10
# - 红（严监管格式非法 / 校验码失败 / 无法解析邮箱 / 日期倒挂 / 同主键冲突）：行 11~16
PHARMA_DEMO_ROWS: list[list[str]] = [
    [
        "SUBJ-001", "LOT-20260315-01", "50mg", "SOP-MFG-008-v2.1",
        "林清远", "13800138001", _synth_id("11010119860412101"), "linqy@example.com",
        "华康生物制药有限公司", "北京市海淀区中关村大街101号", "2026-03-15", "2028-03-14",
    ],
    [
        "SUBJ-002", "LOT-20260315-01", "100mg/day", "SOP-MFG-008-v2.1",
        "周明轩", "13800138002", _synth_id("31010419890721203"), "zhoumx@example.com",
        "华康生物制药有限公司", "上海市徐汇区漕河泾路88号", "2026-03-15", "2028-03-14",
    ],
    [
        "SUBJ-003", "LOT-20260320-02", "2.5mL", "SOP-QA-012-v1.4",
        "沈若薇", "13800138003", _synth_id("44010619911105302"), "shenrw@example.com",
        "瑞安医药科技有限公司", "广东省广州市天河区体育西路66号", "2026-03-20", "2027-09-20",
    ],
    [
        "SUBJ-004", "LOT-20260320-02", "500IU", "SOP-QA-012-v1.4",
        "顾景行", "13800138004", _synth_id("33010619840219405"), "gujx@example.com",
        "瑞安医药科技有限公司", "浙江省杭州市西湖区文三路210号", "2026-03-20", "2027-09-20",
    ],
    # 黄：非严监管列存在无损结构脏值（pharma_gxp 严禁低于 0.95 自动修改 → 全部标黄待审）
    [
        "SUBJ-005", "LOT-20260401-03", "50mg", "SOP-MFG-008-v2.1",
        "陈 思远", "+86 138-0013-8005", _synth_id("32010219900815501"), "chensy@ example.com",
        "公司名称：华康 生物制药有限公司", "江苏省南京市玄武区中山路18号", "2026/4/1", "2028-03-31",
    ],
    [
        "SUBJ-006", "lot-20260401-03", "50 MG", "sop-mfg-008 v2.1",
        "许嘉禾", "138 0013 8006", _synth_id("51010719870930604"), "xujh@example.com。",
        "瑞安医药科技有限公司", "四川省成都市武侯区人民南路39号", "2026-04-01", "2028-03-31",
    ],
    [
        "SUBJ-007", "LOT-20260401-03", "100 mg / day", "SOP-MFG-008-v2.1",
        "陆知遥先生", "138-0013-8007", _synth_id("42010619920311703"), "luzy@example.com",
        "华康生物制药有限公司", "湖北省武汉市武昌区中南路52号", "2026.04.01", "2028-03-31",
    ],
    [
        "subj 008", "LOT 20260410 04", "2.5 ml", "WI-QC-03-R04",
        "韩静姝", "13800138008", _synth_id("61010319881224802"), "hanjs@example.com",
        "安捷临床研究有限公司", "陕西省西安市碑林区长安北路15号", "2026-04-10", "2028-04-09",
    ],
    [
        "SUBJ-009", "LOT-20260410-04", "2片", "WI-QC-03-R04",
        "方 宇辰", "13800138009", _synth_id("12010119930507901")[:14] + " " + _synth_id("12010119930507901")[14:],
        "fangyc@example.com",
        "安捷临床研究有限公司", "天津市和平区南京路99号", "2026-04-10", "2028-04-09",
    ],
    [
        "SUBJ-010", "LOT-20260410-04", "0.5g", "WI-QC-03-R04",
        "唐予安", "13800138010", _synth_id("21010219851018105"), "tangya@example.com",
        "安捷临床研究有限公司", "辽宁省沈阳市和平区青年大街77号", "2026-04-10", "2028-04-09",
    ],
    # 红：日期倒挂（expiry_date < manufacture_date）+ 严监管剂量异常
    [
        "SUBJ-011", "LOT-20260501-05", "-50mg", "SOP-QA-012-v1.4",
        "叶景川", "13800138011", _synth_id("35010219910614201"), "yejc@example.com",
        "华康生物制药有限公司", "福建省福州市鼓楼区五四路120号", "2026-05-01", "2025-12-31",
    ],
    # 红：同 subject_id (SUBJ-003) 对应冲突姓名与身份证（主键关键字段冲突）
    [
        "SUBJ-003", "LOT-20260320-02", "2.5mL", "SOP-QA-012-v1.4",
        "宋婉宁", "13800138012", _synth_id("44010619920108304"), "songwn@example.com",
        "瑞安医药科技有限公司", "广东省广州市天河区体育西路66号", "2026-03-20", "2027-09-20",
    ],
    # 红：同 batch_no (LOT-20260315-01) 对应冲突 sop_version（批号与 SOP 版本冲突）
    [
        "SUBJ-012", "LOT-20260315-01", "50mg", "SOP-MFG-008-v1.0",
        "程知行", "13800138013", _synth_id("37010219890403403"), "chengzx@example.com",
        "华康生物制药有限公司", "山东省济南市历下区泉城路28号", "2026-03-15", "2028-03-14",
    ],
    # 红：非法批号 + 校验码错误身份证 + 无法解析邮箱
    [
        "SUBJ-013", "TBD", "50mg", "DRAFT",
        "何书瑶", "13800138014", _bad_synth_id("11010119860412101"), "invalid-email-no-at",
        "华康生物制药有限公司", "北京市朝阳区建国路108号", "2026-05-12", "2028-05-11",
    ],
    # 红：缺失受试者编号 + 缺失剂量单位 + 日期倒挂
    [
        "", "LOT-20260520-06", "200", "SOP-QA-012-v1.4",
        "苏怀瑾", "13800138015", _synth_id("50010319900909501"), "suhj@example.com",
        "瑞安医药科技有限公司", "重庆市渝中区解放碑路60号", "2026-05-20", "2026-01-10",
    ],
    # 绿：末尾再给一条干净合规记录做收尾参照
    [
        "SUBJ-014", "LOT-20260520-06", "75mg", "SOP-QA-012-v1.4",
        "温知许", "13800138016", _synth_id("43010219870707602"), "wenzx@example.com",
        "瑞安医药科技有限公司", "湖南省长沙市芙蓉区五一大道33号", "2026-05-20", "2028-05-19",
    ],
]


def get_pharma_demo_csv() -> str:
    return render_csv_text(PHARMA_DEMO_HEADER, PHARMA_DEMO_ROWS)


def get_pharma_demo_table() -> TabularData:
    text = get_pharma_demo_csv()
    raw = text.encode("utf-8")
    return TabularData(
        header=list(PHARMA_DEMO_HEADER),
        rows=[list(r) for r in PHARMA_DEMO_ROWS],
        fmt="demo",
        source_name="builtin://pharma_gxp_clinical_batch_demo.csv",
        raw_bytes=raw,
        sha256=sha256_bytes(raw),
    )
