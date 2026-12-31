# TAXI.RIO, a Grana Bot app

Quotes and orders a TAXI.RIO taxi (Rio de Janeiro city hall) from the chat: shows the regular fare and the discounts, orders
only with the person's tap on a card, and follows the ride to the end. The driver is paid directly.
This is not an official TAXI.RIO path: it may stop working.

This repository is a Hermes plugin. Grana Bot clones it to `plugins/app-taxi-rio/` on the user's machine.

## Layout
- `plugin.yaml`, `__init__.py`, `skills/` and the code: the plugin. `version` lives only in `plugin.yaml`.
  - `taxi_app.py`: quote, cards, order and following. `taxi_api.py`: session and calls. `geo.py`: addresses.
    `feed.py`: optional WebSocket. Files, chat and heartbeat come from `grana_kit`, on the Grana Bot machine.
- `grana_app/`: what is specific to Grana Bot. `app.json` (manifest), `icon.svg` and `pages/` (shown in the menu).
- `tests/`

Structure and code are in English; everything the person reads, and the skills, are in Portuguese.
The person's data never lives here: it goes to `app-data/taxi-rio/` (session in `account/`, answers in `config.json`).

## Never seen on the real API
A driver accepting, the ride and its end. `app-data/taxi-rio/shapes.json` keeps keys and types of those answers, never the
values, to fix the field names after the first real ride.

## Releasing
1. Bump `version` in `plugin.yaml`.
2. Green tests, commit on `main`.
3. In `grana-bot`, change this app's `commit` in `catalogo.json`. That fixed commit is what reaches users.

## Tests
    python3 tests/test_taxi.py                                    # no network, with a fake TAXI.RIO
    GRANA_BOT=<grana-bot folder> python3 tests/test_routes.py     # end to end with the router

No test orders a real taxi.
