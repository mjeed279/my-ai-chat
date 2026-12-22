import unittest

from trading import local_llm


class LocalLLM(unittest.TestCase):
    def test_scores_a_fake_model_and_tolerates_bad_json(self):
        import json
        fx = json.load(open(local_llm.FIXTURE, encoding="utf-8"))
        answers = {t: (e, d) for t, e, d in fx["items"]}
        first = fx["items"][0][0]

        def call(path, body):
            head = body["prompt"].rsplit("Headline: ", 1)[1]
            if head == first:
                return {"response": "not json", "eval_count": 10, "eval_duration": 1e9}
            e, d = answers[head]
            return {"response": json.dumps({"event": e, "direction": d}), "eval_count": 10, "eval_duration": 1e9}

        r = local_llm.evaluate("fake", call=call)
        self.assertEqual(r["items"], 20)
        self.assertEqual(r["event_accuracy"], 0.95)
        self.assertEqual(r["valid_json"], 0.95)
        self.assertEqual(r["tokens_per_s"], 10.0)

    def test_labels_outside_the_set_are_rejected(self):
        self.assertEqual(local_llm.parse('{"event": "fed", "direction": "up"}', ["central_bank"]), (None, None))
        self.assertEqual(local_llm.parse('{"event": "central_bank", "direction": "neutral"}', ["central_bank"]),
                         ("central_bank", "neutral"))


if __name__ == "__main__":
    unittest.main()
