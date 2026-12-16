import unittest
from datetime import date

from fineprint.modelsdev import group_models, to_catalog_item


def chat_model(name, release="2026-12-11", canonical=None, outputs=None):
    return {
        "name": name,
        "release_date": release,
        "last_updated": release,
        "canonical_model_id": canonical,
        "status": "live",
        "modalities": {"input": ["text", "image", "pdf"], "output": outputs or ["text"]},
        "limit": {"context": 1000000, "output": 128000},
        "cost": {"input": 2.0, "output": 10.0},
        "tool_call": True,
        "structured_output": True,
        "reasoning": True,
    }


class ModelsDevTests(unittest.TestCase):
    def test_groups_host_entries_to_one_canonical_chat_model(self):
        api = {
            "openai": {
                "models": {
                    "gpt-9": chat_model("GPT-9", canonical="openai/gpt-9"),
                    "gpt-9-highspeed": chat_model("GPT-9 Highspeed", canonical="openai/gpt-9-highspeed"),
                    "gpt-vision": chat_model("GPT Vision", canonical="openai/gpt-vision", outputs=["text", "image"]),
                }
            },
            "fireworks": {"models": {"accounts/openai/models/gpt-9": chat_model("GPT-9", canonical="openai/gpt-9")}},
            "llmgateway": {"models": {"mystery": chat_model("Mystery", canonical=None)}},
        }
        rows = group_models(api)
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(list(by_id), ["openai/gpt-9"])
        self.assertEqual(by_id["openai/gpt-9"]["provider_entries"], 2)
        self.assertEqual(by_id["openai/gpt-9"]["release_date"], date(2026, 12, 11))

    def test_live_first_party_entry_wins_over_deprecated_alias(self):
        api = {
            "deepseek": {
                "models": {
                    "deepseek-v4-flash": {**chat_model("DeepSeek V4 Flash", canonical="deepseek/deepseek-v4.1-flash-1214"), "status": "deprecated"},
                    "deepseek-flash": chat_model("DeepSeek V4.1 Flash 1214", canonical="deepseek/deepseek-v4.1-flash-1214"),
                }
            }
        }
        rows = group_models(api)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "deepseek/deepseek-v4.1-flash-1214")
        self.assertEqual(rows[0]["label"], "DeepSeek V4.1 Flash 1214")

    def test_catalog_item_preserves_chat_features(self):
        group = {
            "id": "openai/gpt-9",
            "label": "GPT-9",
            "creator": "openai",
            "entry": chat_model("GPT-9", canonical="openai/gpt-9"),
        }
        item = to_catalog_item(group)
        self.assertTrue(item["modelsdev_only"])
        self.assertEqual(item["architecture"]["input_modalities"], ["text", "image", "file"])
        self.assertEqual(item["architecture"]["output_modalities"], ["text"])
        self.assertIn("tools", item["supported_parameters"])
        self.assertIn("structured_outputs", item["supported_parameters"])
        self.assertIn("reasoning", item["supported_parameters"])
        self.assertEqual(item["context_length"], 1000000)


if __name__ == "__main__":
    unittest.main()
