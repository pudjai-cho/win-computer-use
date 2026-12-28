"""Tests for offline Windows 11 WinRT OCR worker and tight word-span query matching."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from win_computer_use_mcp.win32.ocr import WindowsOCR, _find_matching_spans


def test_ocr_image_file_recognizes_synthetic_text(tmp_path: Path) -> None:
    img_path = tmp_path / "ocr_sample.png"
    img = Image.new("RGB", (600, 140), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("segoeui.ttf", 36)
    except Exception:
        font = ImageFont.load_default()
    draw.text((24, 42), "Connections Control this PC", fill="black", font=font)
    img.save(img_path, format="PNG")

    ocr = WindowsOCR()
    try:
        res = ocr.ocr_image_file(img_path)
        assert res["ok"] is True
        full_text = " ".join(ln["text"] for ln in res["lines"])
        assert "Connections" in full_text
        assert "Control" in full_text
        matches = _find_matching_spans(res["lines"][0], "control this pc")
        assert len(matches) == 1
        assert matches[0]["text"].lower() == "control this pc"
        # Span width must be narrower than the full line starting at "Connections"
        rx, _ry, rw, _rh = matches[0]["rect"]
        assert rx > 100
        assert rw < 420
    finally:
        ocr.close()


def test_find_matching_spans_exact_avoids_substring_collisions() -> None:
    line = {
        "text": "Open Book Token OK!",
        "words": [
            {"text": "Open", "x": 10, "y": 10, "width": 40, "height": 20},
            {"text": "Book", "x": 60, "y": 10, "width": 40, "height": 20},
            {"text": "Token", "x": 110, "y": 10, "width": 50, "height": 20},
            {"text": "OK!", "x": 170, "y": 10, "width": 30, "height": 20},
        ],
    }
    sub_matches = _find_matching_spans(line, "ok", exact=False)
    assert len(sub_matches) == 3

    exact_matches = _find_matching_spans(line, "ok", exact=True)
    assert len(exact_matches) == 1
    assert exact_matches[0]["text"] == "OK!"

    assert _find_matching_spans(line, "oo", exact=True) == []
    assert _find_matching_spans(line, "book token", exact=True)[0]["text"] == "Book Token"


def test_ocr_capture_bmp_path_smoke() -> None:
    ocr = WindowsOCR()
    try:
        assert ocr.warm() is True
        res = ocr.ocr_capture(
            monitor="primary",
            region=[0, 0, 200, 100],
            include_screen_center=True,
        )
        assert res["ok"] is True
        for line in res.get("lines") or []:
            assert "screen_center" in line and len(line["screen_center"]) == 2
        if "hwnd" in res:
            assert isinstance(res["hwnd"], int)
    finally:
        ocr.close()
