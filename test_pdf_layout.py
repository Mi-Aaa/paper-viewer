"""Regression checks for equation-adjacent prose and collision-safe placement."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pymupdf as pdf

from pdf_layout import compose_page, fit_text, japanese_font, FORMULA_FONT
from server import read_json, run_job, translate, units, write_json


class PlacementTests(unittest.TestCase):
    def test_uses_vertical_clearance_without_touching_equation(self):
        box = pdf.Rect(0, 0, 100, 10)
        obstacle = pdf.Rect(0, 0, 5, 2)
        fit = fit_text('日本語見出し', box, japanese_font(), 7, False, [obstacle])
        self.assertIsNotNone(fit)
        self.assertTrue(all(not row[3].intersects(obstacle) for row in fit[1]))

    def test_rejects_occupied_area(self):
        box = pdf.Rect(0, 0, 100, 10)
        self.assertIsNone(fit_text('翻訳', box, japanese_font(), 10, False, [box]))

    def test_page_break_translates_one_sentence_and_places_both_parts(self):
        with TemporaryDirectory() as temp, pdf.open() as source:
            folder = Path(temp)
            source.new_page(width=400, height=500).insert_text(
                (40, 437), "The model improves efficiency when the")
            source.new_page(width=400, height=500).insert_text(
                (40, 50), "cache stores only the necessary tokens.")
            source.save(folder / "original.pdf")
            write_json(folder / "state.json", {"done": 0})
            with patch("server.translate", return_value="必要なトークンだけを保存すると、モデルの効率が向上する。") as model:
                run_job(folder)
            model.assert_called_once_with(
                "The model improves efficiency when the cache stores only the necessary tokens.")
            state = read_json(folder / "state.json")
            self.assertEqual(state["status"], "complete", state)
            self.assertEqual(state["skipped"], 0)
            with pdf.open(folder / "japanese.pdf") as result:
                self.assertEqual(len(result), 2)
                self.assertIn("必要なトークンだけを保存すると、", result[0].get_text())
                self.assertIn("モデルの効率が向上する。", result[1].get_text())
                self.assertNotIn("The model", result[0].get_text())
                self.assertNotIn("necessary tokens", result[1].get_text())

    def test_recovers_echo_by_translating_clauses(self):
        source = "The model compresses the cache, and it preserves the key information."
        with patch("server.generate_translation", side_effect=[
            source, "モデルはキャッシュを圧縮し、", "重要な情報を保持する。"
        ]) as generate:
            self.assertEqual(translate(source), "モデルはキャッシュを圧縮し、 重要な情報を保持する。")
        self.assertEqual(generate.call_count, 3)

    def test_unchanged_prose_is_reported(self):
        with pdf.open() as document:
            page = document.new_page()
            page.insert_text((40, 60), "The model stores necessary tokens.")
            layout = compose_page(page, lambda source, _: {"en": source, "ja": source}, units)
            self.assertEqual(layout["skipped"], 1)
            self.assertEqual(layout["warnings"][0]["reason"], "translation_echo")
            self.assertIn("necessary tokens", page.get_text())

    def test_chunkkv_page_four(self):
        folder = Path(__file__).parent / '.papers' / '144e6f159987ae32746b0b8210ed3edc1064777bfc8e582c340246a22117839a'
        if not (folder / 'original.pdf').exists():
            self.skipTest('Local ChunkKV regression fixture is not installed')
        cache = {item['en']: item['ja'] for item in json.loads((folder / '4.json').read_text())}
        def resolve(source, verbatim):
            self.assertTrue(verbatim or source in cache, f'Missing cached translation: {source}')
            return {'en': source, 'ja': source if verbatim else cache[source]}
        def formula_spans(page):
            return [(char['c'], tuple(round(v, 3) for v in char['origin']))
                    for block in page.get_text('rawdict')['blocks'] for line in block.get('lines', [])
                    for span in line['spans'] if FORMULA_FONT.search(span['font'])
                    and 505 < span['origin'][1] < 537
                    for char in span['chars'] if not char['c'].isspace()]
        with pdf.open(folder / 'original.pdf') as source, pdf.open() as result:
            expected = formula_spans(source[3])
            result.insert_pdf(source, from_page=3, to_page=3)
            layout = compose_page(result[0], resolve, units)
            self.assertEqual(layout['warnings'], [])
            self.assertEqual(layout['skipped'], 0)
            self.assertEqual(formula_spans(result[0]), expected)
            text = result[0].get_text()
            self.assertNotIn('Chunk Attention Score Calculation:', text)
            self.assertNotIn('of the Key matrix and', text)
            self.assertIn('チャンク', text)
            self.assertTrue(any(region.get('ja_box') for region in layout['regions']))


if __name__ == '__main__':
    unittest.main()
