import os
import unittest
from collections import Counter
from unittest.mock import patch

import app as game_app
from bldl_data import AVAILABLE_LETTERS, QUESTION_BANK


class BldlAccessTests(unittest.TestCase):
    def setUp(self):
        game_app.app.config.update(TESTING=True)
        self.client = game_app.app.test_client()

    def test_questions_are_blocked_before_unlock(self):
        response = self.client.get("/api/bldl/questions")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.get_json()["error"], "請先輸入密碼。")

    def test_entry_is_linked_and_page_reflects_session_lock_state(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn('href="/bldl"', home.get_data(as_text=True))
        self.assertIn('id="bldl-unlock-dialog"', home.get_data(as_text=True))
        self.assertIn('data-bldl-unlocked="false"', home.get_data(as_text=True))
        self.assertIn('href="/guess"', home.get_data(as_text=True))
        self.assertIn('href="/checkers"', home.get_data(as_text=True))

        locked_page = self.client.get("/bldl")
        self.assertEqual(locked_page.status_code, 302)
        self.assertEqual(locked_page.headers["Location"], "/")

        with self.client.session_transaction() as session:
            session["bldl_unlocked"] = True
        unlocked_home = self.client.get("/")
        self.assertIn('data-bldl-unlocked="true"', unlocked_home.get_data(as_text=True))
        unlocked_page = self.client.get("/bldl")
        self.assertEqual(unlocked_page.status_code, 200)
        self.assertIn('data-unlocked="true"', unlocked_page.get_data(as_text=True))

    def test_missing_password_configuration_fails_closed(self):
        with patch.dict(os.environ, {"BLDL_ACCESS_PASSWORD": ""}):
            response = self.client.post(
                "/api/bldl/unlock",
                json={"password": "test-password"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.client.get("/api/bldl/questions").status_code, 401)

    def test_wrong_password_is_rejected_and_does_not_unlock(self):
        with patch.dict(os.environ, {"BLDL_ACCESS_PASSWORD": "test-password"}):
            response = self.client.post(
                "/api/bldl/unlock",
                json={"password": "incorrect"},
            )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.get("/api/bldl/questions").status_code, 401)

    def test_correct_password_unlocks_only_the_same_session(self):
        with self.client.session_transaction() as session:
            session["player_id"] = "existing-player-id"
        with patch.dict(os.environ, {"BLDL_ACCESS_PASSWORD": "test-password"}):
            response = self.client.post(
                "/api/bldl/unlock",
                json={"password": "test-password"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        with self.client.session_transaction() as session:
            self.assertEqual(session["player_id"], "existing-player-id")
            self.assertTrue(session["bldl_unlocked"])

        questions = self.client.get("/api/bldl/questions")
        self.assertEqual(questions.status_code, 200)
        payload = questions.get_json()
        self.assertEqual(len(payload["questions"]), 180)
        self.assertEqual(payload["available_letters"], AVAILABLE_LETTERS)
        self.assertEqual(
            self.client.post("/api/bldl/lock").status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/bldl/questions").status_code, 401)

        another_session = game_app.app.test_client()
        self.assertEqual(
            another_session.get("/api/bldl/questions").status_code,
            401,
        )

    def test_source_bank_has_20_unique_items_per_available_letter(self):
        self.assertEqual(len(QUESTION_BANK), 180)
        abbreviations = [item["abbr"] for item in QUESTION_BANK]
        self.assertEqual(len(abbreviations), len(set(abbreviations)))
        counts = Counter(abbr[0] for abbr in abbreviations)
        self.assertEqual(list(counts), AVAILABLE_LETTERS)
        self.assertTrue(all(counts[letter] == 20 for letter in AVAILABLE_LETTERS))
        self.assertTrue(
            all(item["abbr"] and item["answer"] for item in QUESTION_BANK)
        )


if __name__ == "__main__":
    unittest.main()
