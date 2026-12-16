import json
import unittest
from datetime import date

from fineprint.market_data import (
    attach_modelsdev_metadata,
    build,
    catalog_label_key,
    merge_modelsdev_catalog,
    parse_aa,
    parse_arena_dataset_rows,
)


def group(model_id, label, release=date(2026, 12, 11)):
    return {
        "id": model_id,
        "label": label,
        "creator": model_id.split("/", 1)[0],
        "release_date": release,
        "last_updated": release,
        "provider_entries": 3,
        "entry": {
            "modalities": {"input": ["text"], "output": ["text"]},
            "limit": {"context": 100000, "output": 4096},
            "cost": {"input": 1.0, "output": 2.0},
            "tool_call": True,
            "structured_output": True,
            "reasoning": True,
        },
    }


class MarketDataTests(unittest.TestCase):
    def test_catalog_label_key_ignores_provider_prefix_and_punctuation(self):
        self.assertEqual(catalog_label_key("OpenAI: GPT-6.3 Astra"), catalog_label_key("GPT 6.3-Astra"))

    def test_modelsdev_merge_skips_existing_label_and_adds_missing_model(self):
        openrouter_catalog = [{
            "id": "openai/gpt-9-20261211",
            "canonical_slug": "openai/gpt-9-20261211",
            "name": "OpenAI: GPT-9",
        }]
        groups = [group("openai/gpt-9", "GPT-9"), group("meta/muse-new", "Muse New")]
        merged = merge_modelsdev_catalog(openrouter_catalog, groups)
        ids = [item["id"] for item in merged]
        self.assertEqual(ids, ["openai/gpt-9-20261211", "meta/muse-new"])
        self.assertTrue(merged[1]["modelsdev_only"])

    def test_modelsdev_short_date_matches_openrouter_full_date_release(self):
        openrouter_catalog = [{
            "id": "deepseek/deepseek-v4.1-flash-20261214",
            "canonical_slug": "deepseek/deepseek-v4.1-flash-20261214",
            "name": "DeepSeek: DeepSeek V4.1 Flash",
        }]
        release = date(2026, 12, 14)
        groups = [group("deepseek/deepseek-v4.1-flash-1214", "DeepSeek V4.1 Flash 1214", release)]
        merged = merge_modelsdev_catalog(openrouter_catalog, groups)
        self.assertEqual(len(merged), 1)
        rows = [{"id": "deepseek/deepseek-v4.1-flash-20261214", "label": "DeepSeek: DeepSeek V4.1 Flash"}]
        attach_modelsdev_metadata(rows, groups, date(2026, 12, 15))
        self.assertEqual(rows[0]["label"], "DeepSeek V4.1 Flash 1214")
        self.assertEqual(rows[0]["release_date"], "2026-12-14")
        self.assertTrue(rows[0]["is_recent"])

    def test_modelsdev_metadata_matches_dated_openrouter_row_by_label(self):
        rows = [{"id": "openai/gpt-9-20261211", "label": "OpenAI: GPT-9"}]
        attach_modelsdev_metadata(rows, [group("openai/gpt-9", "GPT-9")], date(2026, 12, 14))
        self.assertEqual(rows[0]["label"], "GPT-9")
        self.assertEqual(rows[0]["release_date"], "2026-12-11")
        self.assertTrue(rows[0]["is_recent"])
        self.assertEqual(rows[0]["modelsdev"]["provider_entries"], 3)

    def test_artificial_analysis_reads_outer_release_record(self):
        record = {
            "release": {"slug": "gpt-9", "name": "GPT-9"},
            "name": "GPT-9 (Max)",
            "deprecated": False,
            "intelligenceIndex": 64.0,
        }
        html = 'self.__next_f.push([1,' + json.dumps(json.dumps(record)) + '])'
        rows = parse_aa(html)
        self.assertEqual(rows["gpt-9"]["score"], 64.0)
        self.assertEqual(rows["gpt-9"]["label"], "GPT-9 (Max)")

    def test_arena_dataset_rows_use_overall_best_rating(self):
        rows = parse_arena_dataset_rows([
            {"model_name": "GPT-9 (Max)", "category": "overall", "rating": 1500.0, "vote_count": 100},
            {"model_name": "GPT-9 (Low)", "category": "overall", "rating": 1400.0, "vote_count": 50},
            {"model_name": "GPT-9 (Max)", "category": "coding", "rating": 1600.0, "vote_count": 200},
        ])
        self.assertEqual(rows["gpt-9"]["score"], 1500.0)
        self.assertEqual(rows["gpt-9"]["votes"], 100)

    def test_build_preserves_platform_scores(self):
        catalog = [{
            "id": "openai/gpt-9",
            "name": "GPT-9",
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
        }]
        usage = [{"model_permaslug": "openai/gpt-9", "total_tokens": 1000, "count": 10}]
        snapshot = build(
            catalog,
            usage,
            {"gpt-9": {"score": 60.0, "label": "GPT-9"}},
            {"gpt-9": {"score": 1500.0, "votes": 25, "label": "GPT-9"}},
            "2026-12-14T00:00:00Z",
        )
        row = snapshot["rows"][0]
        self.assertEqual(row["sources"]["artificial_analysis"]["raw"], 60.0)
        self.assertEqual(row["sources"]["arena"]["raw"], 1500.0)
        self.assertEqual(row["sources"]["openrouter"]["raw"], 1000)
        self.assertEqual(row["sources"]["arena"]["votes"], 25)


if __name__ == "__main__":
    unittest.main()
