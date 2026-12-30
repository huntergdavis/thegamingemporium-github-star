import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tge_github_star as mod  # noqa: E402


SAMPLE_PAGE = """<!doctype html>
<html><body>
<div class="game-controls" data-game-grid data-page-size="2">
  <div class="game-grid">
    <div class="game-card" data-favourite-id="card-one" data-title="First Game" data-date-added="2026-12-30">
      <a class="game-card__link" data-game-id="card-one" href="https://github.com/Ace/First/releases/tag/v1">
        <div class="game-card__image"><img src="/images/one.webp" alt="First Game"></div>
        <div class="game-card__title">First Game</div>
      </a>
    </div>
    <div class="game-card" data-favourite-id="card-two" data-title="Second Game" data-date-added="2026-12-29">
      <a class="game-card__link" data-game-id="card-two" href="https://example.org/project">
        <div class="game-card__image"><img src="/images/two.webp" alt="Second Game"></div>
        <div class="game-card__title">Second Game</div>
      </a>
    </div>
    <div class="game-card" data-favourite-id="card-three" data-title="Third Game" data-date-added="2026-12-28">
      <a class="game-card__link" data-game-id="card-three" href="https://github.com/Bob/Third">
        <div class="game-card__image"><img src="/images/three.webp" alt="Third Game"></div>
      </a>
    </div>
  </div>
</div>
</body></html>
"""


class RecentPageParserTests(unittest.TestCase):
    def test_parses_page_size_cards_and_order(self):
        parser = mod.RecentPageParser()
        parser.feed(SAMPLE_PAGE)
        parser.close()
        self.assertEqual(parser.page_size, 2)
        cards = parser.usable_cards()
        self.assertEqual([c["id"] for c in cards], ["card-one", "card-two", "card-three"])
        self.assertEqual(cards[0]["title"], "First Game")
        self.assertEqual(cards[0]["url"], "https://github.com/Ace/First/releases/tag/v1")
        self.assertEqual(cards[0]["date_added"], "2026-12-30")
        self.assertTrue(all(c["has_image"] for c in cards))
        self.assertEqual(len(mod.select_cards(cards, 2, 1)), 2)
        self.assertEqual(len(mod.select_cards(cards, 2, 2)), 3)
        self.assertEqual(len(mod.select_cards(cards, 2, 0)), 3)


class GitHubUrlTests(unittest.TestCase):
    def test_repo_url_normalization(self):
        self.assertEqual(mod.github_repo_from_url("https://github.com/Ace/First"), "Ace/First")
        self.assertEqual(
            mod.github_repo_from_url("https://www.github.com/Ace/First/releases/tag/v1.0"),
            "Ace/First",
        )
        self.assertEqual(mod.github_repo_from_url("http://github.com/Ace/First.git"), "Ace/First")
        self.assertEqual(mod.github_repo_from_url("https://github.com/Ace/First/tree/main"), "Ace/First")

    def test_non_repo_or_reserved_github_urls_ignored(self):
        for url in [
            "https://github.com/topics/emulation",
            "https://github.com/features/actions",
            "https://github.com/Ace",
            "https://github.com/Ace?tab=repositories",
            "https://gist.github.com/Ace/abc123",
            "https://raw.githubusercontent.com/Ace/First/main/README.md",
            "https://gitlab.com/Ace/First",
            "not a url",
        ]:
            self.assertIsNone(mod.github_repo_from_url(url), url)

    def test_extract_from_anchors_only_and_dedupe(self):
        html = """
        <html><head><script>
          const unrelated = "https://github.com/whatwg/fetch";
        </script></head><body>
          <a href="https://github.com/Ace/First/releases/latest">GitHub</a>
          <a href="https://github.com/Ace/First/issues">Issues</a>
          <a href="https://github.com/Bob/Second">Mirror</a>
          <a href="https://github.com/Ace">Profile only</a>
          <a href="/relative/path">Relative</a>
        </body></html>
        """
        self.assertEqual(
            mod.extract_github_repos_from_html(html, "https://example.org/project/"),
            ["Ace/First", "Bob/Second"],
        )


class StateAndOrderTests(unittest.TestCase):
    def test_order_hash_changes_with_order_and_urls(self):
        a = [{"id": "1", "url": "u1", "title": "a"}, {"id": "2", "url": "u2", "title": "b"}]
        b = [{"id": "2", "url": "u2", "title": "b"}, {"id": "1", "url": "u1", "title": "a"}]
        c = [{"id": "1", "url": "u1-new", "title": "a"}, {"id": "2", "url": "u2", "title": "b"}]
        self.assertEqual(mod.order_hash(mod.order_entries(a)), mod.order_hash(mod.order_entries(a)))
        self.assertNotEqual(mod.order_hash(mod.order_entries(a)), mod.order_hash(mod.order_entries(b)))
        self.assertNotEqual(mod.order_hash(mod.order_entries(a)), mod.order_hash(mod.order_entries(c)))

    def test_processed_card_needs_ok_and_same_url(self):
        state = mod.empty_state("https://example.test/recent/")
        card = {"id": "one", "url": "https://github.com/A/One"}
        self.assertFalse(mod.is_card_processed(state, card))
        state["processed_cards"]["one"] = {"status": "ok", "url": card["url"]}
        self.assertTrue(mod.is_card_processed(state, card))
        changed = dict(card, url="https://github.com/A/One-v2")
        self.assertFalse(mod.is_card_processed(state, changed))
        state["processed_cards"]["one"]["status"] = "failed"
        self.assertFalse(mod.is_card_processed(state, card))


class StarSafetyTests(unittest.TestCase):
    def test_github_client_only_puts_stars(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="Ace/First\n", stderr="")

        original = subprocess.run
        mod.subprocess.run = fake_run
        try:
            client = mod.GitHubClient("gh")
            stars = client.get_starred()
            self.assertEqual(stars, {"ace/first": "Ace/First"})
            client.star("Ace/First")
        finally:
            mod.subprocess.run = original

        self.assertEqual(calls[0][1:4], ["api", "--paginate", "--jq"])
        self.assertEqual(calls[1][1:4], ["api", "--method", "PUT"])
        self.assertEqual(calls[1][-1], "user/starred/Ace/First")

    def test_source_has_no_unstar_or_delete_command(self):
        source = (ROOT / "tge_github_star.py").read_text(encoding="utf-8")
        lower = source.lower()
        for forbidden in [
            '"delete"',
            "removestar",
            "/unstar",
            "unstarred",
        ]:
            self.assertNotIn(forbidden, lower)
        self.assertNotIn("--method\", \"DELETE", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
