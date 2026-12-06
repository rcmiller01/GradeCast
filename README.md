# GradeCast

GradeCast grades comic books from photos. You photograph the covers. A detector marks places that may
be damaged, vision-language models describe and judge each one, and you check the result in an audit
screen before a grade is worked out from the defects that are left.

This repository holds the product's code: the API and grading worker (`impressable-node/`), the web app
(`impressable-pwa/`), the Android and iOS apps (`mobile/`) and the design system (`design-system/`). The
trained detector models and the training photos are not part of it.

It is early work. The hosted service is in a small invite-only test, and some parts do not work outside
it yet: see [What does not work yet](#what-does-not-work-yet).

## Run it on your computer

This starts the API, the web app, a database, a job queue and a photo store on one computer, reachable
only from that computer.

You need [Docker](https://docs.docker.com/get-docker/) with Docker Compose (tested with Compose 5.5),
git, and at least 10 GB of free disk space: the API image alone is about 4 GB. The first build took about
three minutes on the computer this was tested on; a slower connection takes longer.

1. Get the code:

   ```bash
   git clone <address of this repository> gradecast
   cd gradecast
   ```

2. Make your settings file and fill in the four values marked REQUIRED:

   ```bash
   cp .env.example .env
   ```

   Make each one a long random string; `openssl rand -hex 32` prints one. Docker Compose refuses to
   start while any of them is empty.

3. Build and start everything:

   ```bash
   docker compose up -d --build
   ```

   `docker compose ps -a` should then show `setup` as exited with code 0 and the other services as
   running. `setup` brings the database up to date and makes the photo store's bucket; the API starts
   only after it succeeded.

4. Make your account. It asks for a password (8 characters or more) twice:

   ```bash
   docker compose exec api python scripts/accounts.py first-user you@example.com
   ```

   This works once, while there are no accounts. Use a real-looking address: sign-in refuses reserved
   names such as `example.test`. The command prints your account's id and a line like
   `OPERATOR_USER_IDS=...`. Put that line in `.env`, in place of the empty `OPERATOR_USER_IDS=`, so your
   account may run the operator pages, then apply it:

   ```bash
   docker compose up -d
   ```

5. Open http://localhost:8080 and sign in.

If port 8080 or 5031 is already taken on your computer, set `WEB_PORT` or `API_PORT` in `.env` and run
`docker compose up -d --build` again; the web app is then at `http://localhost:<WEB_PORT>`.

### Grading

Comics are graded by a worker that starts only when you ask for it. Put an OpenRouter key in `.env`
(`OPENROUTER_API_KEY`): the describer, the judge and the cover reading call models through it, and the
cost goes to that key. Then choose where proposals come from with `DETECTORS` ([MODELS.md](MODELS.md)
has the detail):

- `DETECTORS=none`: no detector. Comics are read and filed, and you mark the defects yourself in the
  audit.
- `DETECTORS=rfdetr`: your own RF-DETR model, in the folder `MODEL_FOLDER` names (`./models`).
- `DETECTORS=remote`: a detection service, with `DETECTOR_URL` and `DETECTOR_KEY` from its operator.

Start the stack with the worker:

```bash
docker compose --profile grading up -d --build
```

and stop it with `docker compose --profile grading down`. The Jev router (`TYPESAFE_API_KEY`) is
optional; without it every proposed defect goes to the judge, which costs more model calls.

### Everyday commands

| To | Run |
|---|---|
| Stop it | `docker compose down` |
| Start it again | `docker compose up -d` |
| Read the API's log (emails are written here too) | `docker compose logs -f api` |
| Update to newer code | `git pull`, then `docker compose up -d --build` |
| See or manage accounts | `docker compose exec api python scripts/accounts.py --help` |
| Delete everything and start over | `docker compose down -v` (this deletes all accounts, comics and photos) |

The database keeps the password it was first started with. If you change `POSTGRES_PASSWORD` later,
`setup` fails with "password authentication failed"; put the old password back, or start over.

### If something goes wrong

- `docker compose ps -a` shows `setup` exited with 1: `docker compose logs setup` says which step failed.
- The web app says GradeCast cannot be reached: check that `api` is running and healthy
  (`docker compose ps`), and that `PUBLIC_API_ORIGIN` is empty or names the API's address.
- Sign-in fails for an account you just made: confirm the address was accepted (step 4 prints it back),
  and that you are opening the web app at `http://localhost`, not at another address.

### Using it from another device

Sign-in keeps you signed in with a cookie that browsers only accept over HTTPS, or from `localhost` on the
same computer. To use GradeCast from a phone or another computer, put the web app and the API behind
HTTPS addresses (for example with a reverse proxy), set `PUBLIC_WEB_ORIGIN` and `PUBLIC_API_ORIGIN` in
`.env` to those addresses, and run `docker compose up -d --build`. This setup has not been tested yet.

## What does not work yet

- **The hosted detection service.** Subscriptions to it are not open yet, so `DETECTORS=remote` needs
  a detection service of your own (MODELS.md, "Running a detection service"). The trained models are not
  published.
- **Inviting other people.** Sign-up with invite codes also needs final Terms of Use and Privacy Notice
  documents and a mail service. Until then only the first account exists.
- **Using it from another device**, as above.

The open gaps are listed as issues in this repository.

## How the hosted service runs

`compose.control-plane.yml` (the API, the web app and their stores) and `compose.gpu-worker.yml` (the
grading worker) are the files the hosted service runs with, kept here for reference. They expect settings
and secrets that are not in this repository.

## Contributing, security and licences

- [CONTRIBUTING.md](CONTRIBUTING.md): how to run the tests and send a change.
- [SECURITY.md](SECURITY.md): how to report a security problem. Please do not open a public issue for one.
- [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md): what GradeCast uses that others license, and what
  each licence asks.

## Licence and name

GradeCast's code is licensed under the GNU Affero General Public License 3.0 ([LICENSE](LICENSE)). If
you run a changed copy as a service for others, the licence asks you to offer them its source.
GradeCast is not accepting pull requests from outside contributors yet; issues are welcome (see
[CONTRIBUTING.md](CONTRIBUTING.md)). The licence covers the code, not the GradeCast name or logo: see
[TRADEMARK.md](TRADEMARK.md).
