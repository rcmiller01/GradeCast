# Contributing to GradeCast

Thank you for your interest. This page says how changes are taken, how to run the tests and what a
change needs before it is merged.

## Before you start

- **GradeCast is not accepting pull requests from outside contributors yet.** How outside code comes in
  (and the agreement that goes with it) is still to be decided. Issues are welcome: bug reports, ideas
  and questions.
- For anything larger than a small fix, open an issue first and say what you want to change, so the
  approach is agreed before anyone spends time on it.
- Never add model weights, comic cover photos, photos of real people's books, or anyone's personal data
  to this repository. The tests use drawn or generated images.
- Report security problems privately, as [SECURITY.md](SECURITY.md) says, not in an issue.

## Running the tests

### The API and the worker (`impressable-node/`)

The API image already has every library the code uses, so the simplest way to run the backend tests is
inside it. Build it once with `docker compose build api` (after making `.env`, README step 2), then,
from the top of the repository:

```bash
docker run --rm --entrypoint sh -v "$PWD:/src:ro" gradecast-api:local -c \
  "mkdir -p /tmp/work && tar -C /src --exclude=node_modules --exclude=.env -cf - . | tar -C /tmp/work -xf - \
   && cd /tmp/work/impressable-node \
   && pip install -q --user pytest==7.4.4 pytest-asyncio==0.21.2 httpx==0.25.2 \
   && python -m pytest -q -p no:cacheprovider"
```

It copies your checkout into the container, so the tests never write into it. It takes about two minutes;
on 12 Nov 2026 it gave 4,222 passed and 82 skipped. The three test libraries are pinned: the API's test
client does not work with a newer httpx. Some tests are skipped on purpose, for example those that
compare the code with files kept outside this repository, or that need a PostgreSQL database
(`TWO_ACCOUNT_TEST_DATABASE_URL`); add `-rs` to the pytest command to see why each one was skipped.

The backend is Python 3.13, FastAPI and Pydantic 2. One trap: `from __future__ import annotations` breaks
FastAPI route files (the annotations become strings FastAPI cannot read), so route modules do not use it.

### The web app (`impressable-pwa/`)

```bash
cd impressable-pwa
npm ci
npx vitest run
npx tsc -b
npx eslint <the files you changed>
```

The whole of `src` does not pass eslint yet, so lint the files you change.

### The Android app (`mobile/android/`)

It builds with Java 17 (newer Java versions fail the Gradle build): run `./gradlew testDebugUnitTest` in
`mobile/android` with `JAVA_HOME` pointing at a Java 17.

## Sending a change

- Keep a change to one purpose, with its tests in the same pull request.
- For a bug fix, first add a test that fails because of the bug, then the fix that makes it pass.
- Run the tests for every part you touched, and say in the pull request what you ran and what passed.
- Describe what changed and why in plain words. Screenshots help for anything on screen.
