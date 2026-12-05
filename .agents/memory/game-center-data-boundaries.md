---
name: Game Center data boundaries
description: Preserve the number game while extending the browser checkers game and its leaderboard.
---

Game Center changes must preserve existing number-guessing routes, response contracts, player IDs/sessions, tables, and historical scores. Keep checkers scoring in its own table and API namespace. Use additive schema changes and never deduplicate or prune by deleting historical rows. Port the attached Tkinter rules faithfully, including source quirks such as its backward-jump endgame scan.

BLDL access must remain isolated from the other games: keep its password in the `BLDL_ACCESS_PASSWORD` Replit Secret, fail closed when it is missing, and return the question bank only to a session that has unlocked. Prompt for the password from the GAME CENTER home page before navigating; an unlocked session may enter directly, while a locked direct `/bldl` request returns to home. Use a separate BLDL session flag; never replace the shared player ID.

**Why:** the user explicitly requires both games and their data to remain isolated and intact.

**How to apply:** Inspect current handlers and DDL before changing Flask routes or PostgreSQL schema. Use fake databases for score-write tests; use live Neon for safe reads and `EXPLAIN`, not test score inserts. For BLDL, keep access checks server-side, open the home-page password dialog before navigation, and do not serve question data before session unlock.
