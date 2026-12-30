# The Gaming Emporium GitHub Star

Automates the daily "Recent Additions" browsing routine:

1. Fetch <https://thegamingemporium.com/recent/>.
2. Read the client-side pagination page size from the page (`data-page-size`,
   currently **50**). The site renders the full catalogue in one HTML document
   and shows 50 cards at a time with its "Load More" button.
3. For the first page (override with `--pages N`; `--pages 0` = all), follow each
   card's link:
   - A `github.com/<owner>/<repo>` link is used directly.
   - Other external pages are fetched and scanned for GitHub repository links in
     their anchors.
4. Star each discovered repository that isn't already starred.
5. Cache the first page's ordered card list and every processed card/page so
   daily runs compare the previous order with the new order and skip work that
   was already done.

No LLM is involved. The only GitHub write operation is
`PUT /user/starred/{owner}/{repo}` (idempotent star). The code never calls an
unstar/delete endpoint.

## Requirements

- Python 3.9+ (standard library only)
- `gh` CLI authenticated as the account whose stars should be updated
- Network access to `thegamingemporium.com`, linked project pages, and GitHub

## Usage

```sh
python3 tge_github_star.py --dry-run
python3 tge_github_star.py                 # first page (50 cards), star new repos
python3 tge_github_star.py --pages 2       # first two client-side pages (100 cards)
python3 tge_github_star.py --pages 0       # all cards (large initial backfill)
python3 tge_github_star.py --no-gh         # discover only; no GitHub calls, no state write
```

Default state file: `~/.local/state/tge-github-star/state.json` (mode 0600).
It stores:

- `last_order` / `last_order_hash`: the ordered first-page card list as last seen
- `processed_cards`: card IDs that were successfully handled, plus their URLs
- `processed_pages`: external URLs already fetched successfully and the repos found
- `starred`: repos starred by the script
- `last_report`: summary of the last run

Failed external page fetches are not marked as processed and are retried on the
next run. A failure to fetch the source page or a failed GitHub star operation
exits non-zero.

## Safety / constraints

- Star-only: no DELETE, no GraphQL `removeStar`, no repository or account edits.
- Never writes to the site, GitHub repos, or any media mounts.
- `--dry-run` and `--no-gh` never write state and never call a mutating GitHub
  endpoint.
- Non-repository GitHub links (profiles, topics, etc.) are skipped rather than
  scraping unrelated repositories.
- External pages are scanned from anchor `href`s only; a raw GitHub URL inside a
  script tag is not treated as a project link.
- `--pages` defaults to 1 so daily runs cover the first pagination batch.

## Daily install on monkeydluffy

The repository includes user systemd units:

- `systemd/tge-github-star.service` — runs `scripts/run-daily.sh` with `Nice=10`
  and idle I/O class so media services keep priority
- `systemd/tge-github-star.timer` — daily at 06:30 local time, `Persistent=true`

On monkeydluffy:

```sh
git clone https://github.com/huntergdavis/thegamingemporium-github-star.git \
  ~/thegamingemporium-github-star
mkdir -p ~/.config/tge-github-star ~/.local/state/tge-github-star
cp ~/thegamingemporium-github-star/.alert.env.example \
  ~/.config/tge-github-star/alert.env
chmod 600 ~/.config/tge-github-star/alert.env
# Fill in TGE_ALERT_THREAD_ID / SSH target / T3 base dir in alert.env.
install -m 644 ~/thegamingemporium-github-star/systemd/tge-github-star.* \
  ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now tge-github-star.timer
```

`scripts/run-daily.sh` writes output to
`~/.local/state/tge-github-star/last-run.log`. If the Python run exits non-zero,
`scripts/alert-t3.sh` sends the exit code and bounded log tail over SSH to Cell
and uses `t3 thread send` to post the alert into the configured T3 thread.

## Tests

```sh
python3 -m unittest discover -s tests -v
```
