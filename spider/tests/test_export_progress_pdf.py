# -*- coding: utf-8 -*-
"""项目进度 PDF 导出测试（不写项目目录，输出全部走临时目录）。

运行： python tests/test_export_progress_pdf.py
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import export_progress_pdf as epp   # noqa: E402


def _sample_data():
    """最小样例：三种状态各一个模块、一条阻塞问题，保证报告各分支都能走到。"""
    return {
        "project": "测试项目",
        "report_date": "2026-01-01",
        "data_sources": ["样例来源"],
        "data_note": "已完成=仿真闭环；进行中=主链路可用；未开始=部署未启动。",
        "conclusion": {
            "headline": "具备台架联调条件",
            "points": ["仿真流程已跑通。", "真机 0 项有执行记录。", "按三维度分别判断。"],
        },
        "stage": [
            {"dimension": "软件可运行性", "verdict": "达标（桌面/仿真）",
             "evidence": "自检全 0 退出", "gap": "真机路径未跑"},
            {"dimension": "真机接入准备度", "verdict": "低 / 尚未开始",
             "evidence": "无部署记录", "gap": "标定、依赖、模型、部署"},
        ],
        "stage_summary": "能跑、能演示、能回归；下一阶段是台架联调。",
        "modules": [
            {"id": 1, "name": "步态与控制", "status": "done", "status_text": "已完成（仿真级）",
             "evidence": "四工况自检通过", "hardware": "未验证"},
            {"id": 2, "name": "语音 ASR", "status": "partial", "status_text": "进行中",
             "evidence": "asr.backend: text", "hardware": "未验证（llama-server/GGUF）"},
            {"id": 3, "name": "真机部署", "status": "todo", "status_text": "未开始",
             "evidence": "仅配置模板", "hardware": "未验证"},
        ],
        "verified": [
            {"id": "V1", "item": "编译", "cmd": "python -m compileall -q srobot",
             "result": "无错误输出", "exit": "0"},
        ],
        "selftest": [
            {"case": "正常", "gait": "交替四足", "speed": "0.083 m/s",
             "bounce": "4.3 mm", "margin": "35.3 mm", "slip": "0"},
        ],
        "test_stats": ["测试总数：样例 1 项"],
        "issues": [
            {"id": "P-01", "level": "阻塞", "problem": "行程仍是 mock 值",
             "scope": "整机行走", "state": "未处理；需真机标定"},
            {"id": "P-04", "level": "建议", "problem": "U 盘路径未知",
             "scope": "自启", "state": "待确认"},
        ],
        "acceptance": {"name": "真机验收 H1-H9", "detail": "共 9 项", "done": 0, "total": 9},
        "next_stage": "单舵机台架联调",
    }


def test_wrap_text_long_ascii_token_split():
    """超宽 ASCII token（如 llama-server/GGUF）必须硬拆，不允许整行超宽。"""
    fnt = epp.load_fonts()["small"]
    max_w = 177
    lines = epp.wrap_text("未验证（Pi llama-server/GGUF）", fnt, max_w)
    assert lines
    for ln in lines:
        assert fnt.getlength(ln) <= max_w + 2, (ln, fnt.getlength(ln))


def test_wrap_text_cjk_boundary():
    """中文逐字折行不超宽，且不丢字。"""
    fnt = epp.load_fonts()["body"]
    text = "软件具备进入单舵机台架联调的条件，不具备直接整机行走的条件。"
    lines = epp.wrap_text(text, fnt, 300)
    joined = "".join(lines)
    assert "".join(text.split()) == "".join(joined.split())   # 内容无丢失
    for ln in lines:
        assert fnt.getlength(ln) <= 300 + 2


def test_wrap_text_keeps_newlines():
    fnt = epp.load_fonts()["small"]
    lines = epp.wrap_text("第一行\n\n第三行", fnt, 500)
    assert lines == ["第一行", "", "第三行"]


def test_build_and_write_pdf(tmp_path):
    pages = epp.build_report(_sample_data(), epp.load_fonts())
    assert len(pages) >= 1
    for p in pages:
        assert p.size == (epp.PAGE_W, epp.PAGE_H)

    out = tmp_path / "报告.pdf"
    epp.write_pdf(pages, str(out))
    raw = out.read_bytes()
    assert raw.startswith(b"%PDF")
    assert raw.count(b"/Type /Page ") == len(pages)
    assert b"/MediaBox [0 0 595.28 841.89]" in raw
    assert b"/Subtype /Image" in raw
    assert b"startxref" in raw and b"%%EOF" in raw


def test_real_assets_data_builds(tmp_path):
    """真实 assets/progress.json 必须可完整走通（回归护栏）。"""
    data_path = os.path.join(epp.ROOT, "assets", "progress.json")
    if not os.path.exists(data_path):
        pytest.skip("assets/progress.json 不存在")
    with open(data_path, encoding="utf-8") as f:
        data = json.load(f)
    assert len(data["modules"]) == 14
    pages = epp.build_report(data, epp.load_fonts())
    assert 3 <= len(pages) <= 10      # 内容量合理，分页不失控
    out = tmp_path / "real.pdf"
    epp.write_pdf(pages, str(out))
    assert out.stat().st_size > 100 * 1024


def test_cli_end_to_end(tmp_path):
    data_path = tmp_path / "d.json"
    data_path.write_text(json.dumps(_sample_data(), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "o.pdf"
    rc = epp.main(["--data", str(data_path), "--out", str(out)])
    assert rc == 0
    assert out.exists() and out.read_bytes().startswith(b"%PDF")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
