"""Unit tests for configuration, geometry helpers, OCR text cleaning and classifier utilities."""

from __future__ import annotations

import pytest

from pdf_to_docx.config import ConversionConfig
from pdf_to_docx.digital_extractor import int_color_to_rgb, map_pdf_font_to_word
from pdf_to_docx.models import BBox, ConversionResult, PageIR
from pdf_to_docx.ocr import clean_ocr_text


class TestConfigValidation:
    def test_defaults_are_page_faithful_and_safe(self) -> None:
        config = ConversionConfig()
        assert config.layout_mode == "exact"
        assert config.detect_page_furniture is True
        assert config.emit_headers_footers is True
        assert config.max_render_pixels >= 1_000_000
        assert config.ocr_timeout_s > 0

    @pytest.mark.parametrize("mode", ["flow", "exact"])
    def test_valid_layout_modes(self, mode: str) -> None:
        assert ConversionConfig(layout_mode=mode).layout_mode == mode  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"layout_mode": "layered"},
            {"ocr_mode": "sometimes"},
            {"ocr_engine": "magic"},
            {"dpi": 40},
            {"dpi": 900},
            {"min_ocr_confidence": 1.5},
            {"min_ocr_confidence": -0.1},
            {"max_render_pixels": 10},
            {"ocr_timeout_s": 0},
            {"pages": []},
            {"pages": [0, 1]},
        ],
    )
    def test_invalid_values_raise(self, kwargs: dict) -> None:
        with pytest.raises(ValueError):
            ConversionConfig(**kwargs)

    def test_effective_dpi_is_capped_for_huge_pages(self) -> None:
        config = ConversionConfig(dpi=600, max_render_pixels=40_000_000)
        # A 100x100 inch page at 600 DPI would be 3.6e9 pixels.
        assert config.effective_dpi(7200, 7200) < 600
        # A letter page at 600 DPI is ~33.7 MP and still fits the default budget.
        assert config.effective_dpi(612, 792) == 600

    def test_effective_dpi_never_goes_below_floor(self) -> None:
        config = ConversionConfig(dpi=300, max_render_pixels=1_000_000)
        assert config.effective_dpi(20000, 20000) >= 72


class TestBBox:
    def test_properties(self) -> None:
        box = BBox(10, 20, 30, 50)
        assert box.width == 20
        assert box.height == 30
        assert box.area == 600
        assert box.cx == 20
        assert box.cy == 35

    def test_intersection_and_overlap(self) -> None:
        a = BBox(0, 0, 10, 10)
        b = BBox(5, 5, 15, 15)
        assert a.intersection_area(b) == 25
        assert a.overlap_ratio(b) == 0.25
        assert a.intersection_area(BBox(20, 20, 30, 30)) == 0.0

    def test_expanded_and_union(self) -> None:
        assert BBox(0, 0, 1, 1).expanded(2) == BBox(-2, -2, 3, 3)
        assert BBox.union_all([BBox(0, 0, 1, 1), BBox(2, 3, 4, 5)]) == BBox(0, 0, 4, 5)
        assert BBox.union_all([]) == BBox(0, 0, 0, 0)

    def test_negative_size_is_clamped(self) -> None:
        assert BBox(5, 5, 1, 1).width == 0.0


class TestOcrTextCleaning:
    def test_ligatures_are_normalised(self) -> None:
        assert clean_ocr_text("efﬁcient workﬂow") == "efficient workflow"

    def test_soft_hyphens_and_zero_width_are_removed(self) -> None:
        assert clean_ocr_text("docu\u00adment \u200bhere") == "document here"

    def test_whitespace_is_collapsed(self) -> None:
        assert clean_ocr_text("a \t  b") == "a b"

    @pytest.mark.parametrize("noise", ["|", "|||", "__", "~~"])
    def test_pure_noise_is_dropped(self, noise: str) -> None:
        assert clean_ocr_text(noise) == ""

    def test_empty_input(self) -> None:
        assert clean_ocr_text("") == ""


class TestFontAndColourMapping:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("BCDEEE+Arial-BoldMT", "Arial"),
            ("ABCDEF+TimesNewRomanPSMT", "Times New Roman"),
            ("XYZABC+CourierNewPSMT", "Consolas"),
            ("Calibri", "Calibri"),
            ("SomeUnknownFont", "Calibri"),
            (None, "Calibri"),
        ],
    )
    def test_font_mapping(self, raw: str | None, expected: str) -> None:
        assert map_pdf_font_to_word(raw) == expected

    def test_near_black_colour_is_left_automatic(self) -> None:
        assert int_color_to_rgb(0x000000) is None
        assert int_color_to_rgb(0x111111) is None

    def test_colours_are_split_into_rgb(self) -> None:
        assert int_color_to_rgb(0xFF0000) == (255, 0, 0)
        assert int_color_to_rgb(0x1F6FEB) == (0x1F, 0x6F, 0xEB)


class TestResultModel:
    def test_defaults(self) -> None:
        result = ConversionResult(
            input_path="a.pdf",
            output_path="a.docx",
            total_pages=1,
            digital_pages=1,
            scanned_pages=0,
            tables_extracted=0,
            images_preserved=0,
            paragraphs_created=0,
            headings_created=0,
            lists_created=0,
        )
        assert result.warnings == []
        assert result.page_furniture == []
        assert result.layout_mode == "exact"

    def test_page_ir_defaults(self) -> None:
        page = PageIR(page_number=1, width_pt=612, height_pt=792)
        assert page.blocks == [] and page.text_lines == []
        assert page.margin_left == 54.0
