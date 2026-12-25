# MealAgent

An adaptive grocery system. It reads your preferences, pantry and past feedback, asks
Claude for a meal plan covering as many days as you choose, and turns that plan into a shopping list. It can fill
your Save-On-Foods cart from the list; you check out and pay. A `confirm` step closes the
loop afterwards. Everything is local: Python scripts, flat JSON files, an optional browser
UI and a small Chrome extension.

## Setup

Requires Python 3.11+ and an Anthropic API key.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Then run `python app.py`. The first time, a welcome page asks for your API key (saved in
`.env`), the basics and what's in your kitchen. Preferences start filled in with an example.

## Giving it to someone else

```powershell
pip install -r requirements-build.txt
winget install JRSoftware.InnoSetup --scope user
python installer/build.py      # makes dist/MealAgent-Setup.exe
```

Send them `dist/MealAgent-Setup.exe` and `installer/Read me first.txt`, plus an API key of
their own with a spending limit. They don't need Python. For an update, raise `VERSION` in
`paths.py`, build again and send the new installer; their data is kept.

The installed app keeps its data in `%LOCALAPPDATA%\MealAgent`, with a `mealagent.log` for
problems. To see the first run yourself, set `MEALAGENT_DATA` to an empty folder and run
`python app.py`.

Your own `profile.json`, `pantry.json`, `feedback.json` and `product_map.json` aren't in git
any more, but older commits still hold them, so don't share the repository.

## Browser UI

```powershell
python app.py        # opens http://127.0.0.1:8765; Ctrl-C to stop
```

Everything below, on one page with four tabs:

- **This order** walks through Plan → Shop → Confirm → Feedback and highlights the next step.
  On Plan you choose how many days to cover, adjust the meal counts and add a request.
- **Preferences** holds your answers: restrictions, targets, budget, meal types, items to
  always buy and snacks. Amounts are for your usual order length; other lengths are scaled.
  It's also where you choose the Claude models for meal planning and grocery matching.
- **Pantry** shows staples by category. Click one to switch it between in stock and out.
- **History** lists past orders with your feedback.

It uses the same files as the commands, so you can mix the two freely. Only this computer
can reach it; use "Copy list" to take the shopping list with you. Options: `--port`,
`--no-browser`. It opens in Chrome if that's installed, because the cart extension needs it.

## Filling a cart at Save-On-Foods

One-time setup, in Chrome:

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked** and choose this project's `extension` folder.
3. Open MealAgent in Chrome at http://127.0.0.1:8765 (the extension only knows this port).
4. On the **Shop** step, click **Test connection**. It opens a Save-On-Foods window for you
   to sign in and choose your store, then searches for milk. It adds nothing.

For each order, on the **Shop** step:

1. **Find these groceries** searches the store for each item, and Claude picks products and
   pack counts (one or two small paid calls).
2. Check the choices. Swap products, change counts or untick items. Amounts go to the nearest
   whole pack, up to 30% short (10% for "always buy" items), and the page says when it
   rounded down. The estimated total is compared with your budget.
3. **Fill my cart** first removes everything already on your Save-On list, then adds this
   order and opens your cart. The removed items are named on the page.
   Bulk items are ordered in grams, to the nearest amount the store allows.
4. To change something, edit it here and click **Update my cart**. It adds, removes and
   changes amounts only for the lines you edited. **Empty and refill** starts over.
5. Check the cart in the Save-On window, choose a time and pay.
6. Confirm the order in MealAgent to restock the pantry.

Leave both windows open and visible while it works. It pauses for you if the store asks for a
sign-in, a time slot or a check that you're human. It never opens checkout. Products that were
added are remembered in `product_map.json` and reused next time.

What it last read from the store's page is saved to `order_debug.json`, for fixing problems. After changing
or updating the extension, click its reload button in `chrome://extensions`, then reload both
pages.

## Workflow (command line)

```powershell
python meal_planner.py        # 1. generate meal_plan.json (--days 10, --note "no fish")
python shopping_list.py       # 2. build the shopping list (read-only on the pantry)
# 3. order the groceries yourself, or fill a cart from the browser UI
python shopping_list.py confirm   # 4. mark restocked staples as in stock
python feedback.py            # 5. record the plan and your reaction for next time
```

1. **`meal_planner.py`** snapshots the pantry (in-stock and out-of-stock staples, so the
   planner uses exact pantry names for both), then makes one Claude call using
   `meal_planner_prompt.md` (the fixed rules) and a message built from your answers, this
   order's length and counts, past orders and the packs you bought before. The output is
   validated and written to `meal_plan.json`. It refuses to overwrite a plan that
   `feedback.py` hasn't recorded; use `--force` to override.
2. **`shopping_list.py`** splits the plan into *fresh* items (with quantities), staples to
   *restock*, and *untracked* staples. A fresh or untracked line whose name is close to a
   pantry key (`frozen shelled edamame` vs `frozen edamame`) is marked
   `⚠ pantry has '…'`. It prints the list and saves `shopping_list.json`.
   Options: `--flat`, `--json`, `--plan PATH`.
3. **`shopping_list.py confirm`** marks the restock items as in stock (same as
   `pantry.py stock --no`) and prints the `pantry.py stock` command for any ⚠ line you
   bought. A second run is a no-op.
4. **`feedback.py`** appends the order to `feedback.json` with its length and the day it was
   planned (`planned_on`), so the planner judges recency by date. Options:
   `--feedback "text"`, `--skip-feedback`, `--dry-run`, `--force`.

## Pantry

The pantry tracks staples (spices, oils, sauces, dry goods) as `have` or `out`, with no
quantities. Manage it only through `pantry.py`, never by editing `pantry.json`:

```powershell
python pantry.py list [--status have|out] [--category CAT] [--json]
python pantry.py add ITEM [--category CAT]
python pantry.py remove ITEM
python pantry.py stock ITEM [ITEM ...] [--yes|--no]
python pantry.py out ITEM [ITEM ...]
```

See `PANTRY_AGENT.md` for details.

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest
```

The tests use temporary files and never touch your real pantry, plan or history. They
make no API calls.

## Files

| File | Purpose |
|---|---|
| `app.py` / `ui/` | Browser UI: local server / page |
| `order.py` / `extension/` | Product matching and order state / Chrome extension for Save-On-Foods |
| `order.json` / `order_debug.json` | Current order / what the extension last got stuck on (both gitignored) |
| `product_map.json` | Products bought before, with sizes and prices, by item name |
| `profile.json` / `preferences.py` | Your answers from the Preferences tab / scaling them to one order |
| `meal_planner_prompt.md` | Planner system prompt |
| `pantry.json` / `pantry_snapshot.json` | Pantry state / `in_stock` + `out_of_stock` snapshot sent to the planner |
| `meal_plan.json` | The current order's validated plan, with what was asked for |
| `shopping_list.json` | Generated list (gitignored) |
| `feedback.json` | Rolling history of past orders |

For the original design and its rationale, see `design_plan.md` (historical; the notes at
its top list what has changed since).
