# 🎁 GiftStash

A private, self-hosted holiday gift tracker for one household.

- **Track every gift**: who it's for, who it's from (great when the kids "give" to each other), where and when you bought it, the cost, gift size (stocking stuffer → big gift), status, order and tracking numbers, return-by date, notes and receipts.
- **Hide gifts in plain sight**: keep gifts in their plain shipping boxes and stick a printed label on each. The label shows only a boring code and a QR code. Scanning it opens that gift in the app, after you sign in.
- **See the big picture**: a dashboard with spend per person vs budget, a fairness check by gift size, a giver → recipient matrix, spend by store and week, and what's still in transit.

It's a small Flask + SQLite app with no external services, no tracking and no JavaScript frameworks.

## Quick start

### Docker (recommended)

Each release is published as `ghcr.io/thelvsq/giftstash` (`:latest`, or a version such as `:0.1.0`), for amd64 and arm64. A `compose.yaml` like this is all you need:

```yaml
services:
  giftstash:
    image: ghcr.io/thelvsq/giftstash:latest
    container_name: giftstash
    restart: unless-stopped
    user: "1000:1000"            # `id -u`:`id -g` of the user who owns ./data
    ports:
      - "8000:8000"
    environment:
      BASE_URL: http://192.168.1.50:8000   # the address your phone uses
    volumes:
      - ./data:/data
```

```bash
mkdir -p data
docker compose up -d
docker compose logs giftstash | grep "setup code"
```

Open `http://<your-server>:8000`, enter the setup code and create your account.

To update: `docker compose pull && docker compose up -d`. The database upgrades itself on start; back up `data/` first if you like.

The `compose.yaml` in this repo does the same and reads settings from `.env` (`cp .env.example .env`). Add `--build` to build from your checkout instead.

### Without Docker

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run gunicorn -b 0.0.0.0:8000 -w 1 --threads 4 wsgi:app
```

The setup code is printed in the terminal and saved in `data/setup-code.txt`.

Want to look around first? On an empty install, `uv run flask --app wsgi demo-data --with-demo-login` adds made-up sample gifts and a `demo` / `demo-password-123` login. Don't do this on your real install.

## Printing labels

1. Go to **Settings → Address for QR codes** and enter the address your phone uses to reach the app, such as `http://192.168.1.50:8000`. Don't use `localhost`: a phone can't open it.
2. Print a gift's label: press **Print label** on the gift's page, or open **Labels**, tick several gifts, pick a label size and press **Preview & print**. A gift gets its label the first time you print it.
3. Stick the label on the gift's shipping box. Several gifts in one package? Edit the second gift and set **Label → Same label as …** so they share one label.
4. In the print dialog (Chrome or Edge work best):
   - choose your label printer,
   - set the paper size to the label size (add a custom size in the printer driver if it isn't listed),
   - margins **None**, scale **100%**, headers and footers **off**.

   Chrome on a Mac prints labels that are wider than tall sideways from its own print dialog. Press **⌥⌘P** on the preview page to open the system dialog instead.

Each label prints on its own page. The default size is 3 × 2 in; add your own sizes under **Settings → Label sizes** in inches or millimetres.

Scanning a label opens its gift (or, for a shared label, the list of gifts on it) after you sign in.

What's on a label: the QR code and the label code (`BOX-007`). You can optionally add the storage spot, recipients' initials (kids can read these!) or an extra line of text such as "Household · Misc".

## Printing gift tags

A gift tag goes on the wrapped gift: **To**, **From**, a greeting ("Happy Holidays" by default) and a small QR code.

- Press **🏷 Print gift tag** on a gift's page, or tick gifts on **Labels** and press **🏷 Print gift tags**. Each gift gets its own tag.
- Change the size or the greeting at the top of the tag sheet. The greeting is remembered; leave it empty for none.
- Want a funny "From"? Edit the gift and fill in **"From" on the gift tag** (e.g. "Your elf"). Only the tag prints it; the dashboard still counts the real giver.
- The QR is the gift's label link, so it opens the gift after you sign in. A gift with no giver or recipient gets a blank line to write on.
- Tags are black on white, so they print on label printers as well as on paper. Print settings are the same as for labels.
- Printer that only prints from its own phone app? Under each tag, **Use a printer app** has the tag as a 300 dpi picture to save or share. It uses Georgia, or Liberation Serif (installed in the Docker image); without either it falls back to a plainer built-in font.

## Privacy and security

- Every page, receipt and QR link requires sign-in. The first login is an admin; add more (e.g. your partner) under **Settings → Logins**.
- **Who sees what:** each login is linked to a person. You see a gift if you're its giver, or in the group that gives it (e.g. "Mom & Dad"), if it was shared with you, or if you added it. You never see a gift that's for you, unless you added it yourself. Make "Santa" a group of both parents if you both want to see Santa's gifts.
- First-run setup needs a one-time code from the server log, so nobody else on your network can claim the app.
- QR codes contain only an opaque link (`/b/k3J9…`), never a gift or a name. The sign-in page title is configurable ("Storage Inventory" by default).
- Passwords are hashed; failed logins are throttled; forms are CSRF-protected; receipts are served only through an authenticated route.
- If you expose it to the internet, put it behind HTTPS (a reverse proxy or a tunnel) and set `COOKIE_SECURE=1` and `TRUST_PROXY=1`.

## Configuration

All optional, via environment variables or `.env`:

| Variable | Default | Purpose |
|---|---|---|
| `BASE_URL` | the address in use | Where QR codes point. The Settings page overrides it. |
| `DATA_DIR` | `./data` (`/data` in Docker) | Database, receipts and secret key. |
| `COOKIE_SECURE` | `0` | `1` when served over HTTPS. |
| `TRUST_PROXY` | `0` | `1` behind a reverse proxy. |
| `SESSION_DAYS` | `30` | How long "Keep me signed in" lasts. |
| `SECRET_KEY` | generated | Session signing key; generated into `data/secret_key` if unset. |

## Backups

Everything lives in `data/`: `giftstash.db` plus the `receipts/` folder. Back up that folder. **Gifts → Export CSV** gives you a spreadsheet copy.

## Forgot your password?

An admin can set a new password for any login under **Settings → Logins**. If nobody can sign in, run this where the app runs (Docker: `docker exec giftstash flask --app wsgi reset-password <username>`):

```bash
uv run flask --app wsgi reset-password <username>
```

It prints a new password. Sign in and change it under **Settings**.

## Development

```bash
uv sync
uv run pytest
uv run flask --app wsgi run --debug
```

## Releasing

1. Set the new version in `pyproject.toml` (e.g. `0.2.0`) and commit it.
2. Tag and push: `git tag v0.2.0 && git push origin main v0.2.0`.

GitHub Actions runs the tests, builds the image for amd64 and arm64, pushes `:0.2.0`, `:0.2` and `:latest` to `ghcr.io/thelvsq/giftstash`, and creates a GitHub Release with the changes. The tag must match the version in `pyproject.toml`, or nothing is published.

## License

MIT
