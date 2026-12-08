# PrintQ

[![CI](https://github.com/TrebMcaf/PrintQ-Macarambon-MilbertJr-G01/actions/workflows/ci.yml/badge.svg)](https://github.com/TrebMcaf/PrintQ-Macarambon-MilbertJr-G01/actions/workflows/ci.yml)

PrintQ is a pre-order and queue system for a campus print shop. Students upload their PDFs, choose
the paper size, color, copies and binding, and get a tracking code. The shop sees every order in a
queue and updates its status until it is ready for pickup. Payment is still done at the counter.

Built with Django 5.2 and PostgreSQL (Supabase) for CSIT327 Information Management 2.

## Features

- Student sign up, login and logout, with passwords hashed by Django
- Three roles, each with its own dashboard: Student, Operator and Admin
- Profile page where users can update their name, email, contact number and password
- PDF upload (up to 5 files, 25 MB each) with page counting and a price review before placing the order
- Order tracking by code, and cancelling while the order is still pending
- Students can edit the notes on a pending order, and search and filter their orders
- Operator queue: Pending, Printing, Ready, Completed, with every status change logged
- Operators can search the queue, pause and resume online orders, and scan a customer's QR code to open an order
- Operators can browse every order, including completed and cancelled ones, and filter by status, date and search text
- Admin pages for managing students, operators, shop details and print rates
- Students (or an admin) can delete the uploaded files of a completed or cancelled order. The stored PDFs and file names are removed; the order, prices and history are kept
- Students confirm their email address with a link before they can log in (an admin can confirm one by hand)
- A public Privacy Notice, with a consent checkbox on sign up (Data Privacy Act of 2012)
- Forgot password: a link emailed to the account, valid for 1 hour and usable once. The answer is the same whether or not the email has an account
- Admins can anonymize an account: the name, email, contact number, order notes and stored files are permanently removed, and the orders and their history are kept
- Reports of finished orders by day, week, month and year (orders completed, pages printed, revenue collected, orders cancelled), with a CSV download for audits. Select a period to see the orders counted in it

## Roles

| Role | What they can do |
|---|---|
| Student | Place orders, track, search, cancel and edit the notes of their own orders, show an optional QR code, edit their profile |
| Operator | Work through the queue, search it, browse all orders with filters, scan QR codes, download files, update order status, pause and resume online orders, view the reports |
| Admin | Oversee students and operators, add operator accounts, deactivate or anonymize accounts, edit shop details and print rates, view the reports (admins cannot open the queue or the uploaded files) |

Students register through the sign up page. Operator accounts are created by an admin. The first
operator and admin accounts are created by the `seed` command using the emails and passwords in `.env`.

## Core feature: online print orders

This is the main thing PrintQ exists to do (Project Development 2). It works end to end through the
database (`orders`, `order_items`, `order_status_logs`), the Django views, forms and URLs in `orders/`,
and the templates in `templates/orders/`. Every order belongs to the student who placed it
(`orders.user`, a ForeignKey to `users`), and what a person can see or do depends on their role.

**The flow**

1. A student opens New order, uploads up to 5 PDFs, and picks the paper size, color, copies and binding for each.
2. The confirmation page shows the price per file and the total. The student confirms or discards the draft.
3. The order gets a tracking code like `PQ-2026-0001`, and its price is locked at that moment.
4. The operator sees it in the queue (Waiting, Printing, Ready for pickup), downloads the files and moves it along.
5. The student collects it and pays at the counter. The operator marks it Completed.

**CRUD**

| Operation | In the app | Who |
|---|---|---|
| Create | New order, then the confirmation page | Student |
| Read | My orders (with search and status filter), order details, operator queue (with search), the operator's All orders page (status, date and search filters), Track page | Student (own orders), operator and admin (all) |
| Update | Advance the status; edit the notes of a pending order | Operator; student (own pending orders) |
| Delete | Cancel a pending order. Orders are never removed, so the audit log stays complete | Student (own pending orders) |

**Optional QR code.** A student can tap **Show QR** on an active order to reveal a QR code. It only helps
a merchant find the order quickly without typing the code. Operators have **Scan QR** in the menu and next
to the queue search: a live camera, **Scan from a photo**, and a typed-code box. A scanned code opens that
order. The live camera needs HTTPS or `localhost`; the photo and typed-code ways work anywhere.
Printing never depends on the QR code.

## Deployment

- **Deployment link:** https://printq.kinuseka.us (HTTPS, public, no hosting login needed)
- **Final SDD:** `docs/PrintQ-Macarambon-MilbertJr-G01-SDD.pdf` (and `.docx`)
- **Where it runs:** a self-managed Linux server (not Render or Railway), with the database on a hosted
  PostgreSQL service (Supabase). No SQLite and no local database is used in production.

### Test accounts (test passwords only)

| Role | Email | Password |
|---|---|---|
| Student | `student@printq.test` | `nope1089` |
| Operator | `operator@printq.test` | `test123` |
| Admin | `admin@printq.test` | `test123` |

A new student sign up on the live site must be confirmed with a link emailed to the address given, so use a real
inbox for it. The three accounts above are already confirmed and work without any email.

### Deployment steps followed

1. Merged the finished work into `main` through pull requests (work branch, then `develop`, then `main`).
2. Created a hosted PostgreSQL database and put its address in `DATABASE_URL` on the server. Secrets
   (`DJANGO_SECRET_KEY`, `DATABASE_URL`, storage keys) live only in the server's `.env`, never in the code.
3. Set `DJANGO_DEBUG=0`, and `DJANGO_ALLOWED_HOSTS` and `DJANGO_CSRF_TRUSTED_ORIGINS` to `printq.kinuseka.us`.
4. Deployed `main` with the GitHub Actions workflow `Deploy` (it runs after CI passes on `main`; `deploy/deploy.cmd` does the
   same by hand). It runs the checks, uploads the code over SSH, installs
   `requirements.txt` in a virtual environment, runs `python manage.py migrate`, runs
   `python manage.py collectstatic` (static files are served by WhiteNoise), seeds the starter accounts,
   and reloads the app under PM2.
5. gunicorn (2 workers, port 8010) serves the app, behind Cloudflare, which provides HTTPS.
6. Set the `EMAIL_*` settings so the sign up confirmation email is sent through Amazon SES over SMTP. The server's
   network provider blocks outbound SMTP on ports 587 and 465, so the live site uses `EMAIL_PORT=2587`, which SES
   also accepts.
7. Opened the site in a private window and checked login, the core feature (placing and tracking an
   order, the operator queue) and the custom 404 page.

Full details, rollback and the server layout are in `deploy/DEPLOY.md`.

## Setup

1. Create and activate a virtual environment:
   ```
   python -m venv venv
   venv\Scripts\activate
   ```
2. Install the requirements (this includes `segno`, which draws the QR codes):
   ```
   pip install -r requirements.txt
   ```
3. Optional: copy `.env.example` to `.env` (every setting is explained inside it). Without a `.env`, or with
   `DATABASE_URL` empty, PrintQ uses a local SQLite file and keeps uploads in `private_uploads/`, so you can
   run it without any database server.
4. Create the tables and the starting data:
   ```
   python manage.py migrate
   python manage.py seed
   ```
   `seed` prints the operator and admin passwords once, unless you set `SEED_OPERATOR_PASSWORD` and
   `SEED_ADMIN_PASSWORD` in `.env`.
5. Run the server and open http://localhost:8000:
   ```
   python manage.py runserver
   ```

## Email confirmation

A new student account is created as unconfirmed. PrintQ emails a link that works for 24 hours, and the
student can log in only after opening it. The link is signed with Django's own tools, so there is no extra
table, and it stops working if the email changes. The "Check your email" page lets the student ask for a new
email once a minute. Accounts that already existed, the starter accounts and accounts an admin creates are
confirmed. An admin can also open a student's page and press **Mark email as confirmed**.

- **With a mail server:** fill in `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER` and `EMAIL_HOST_PASSWORD` in
  `.env` (Gmail, Brevo and a local mail server are shown in `.env.example`). Django's SMTP backend then sends
  the mail, and confirmation is required.
- **Without a mail server (the default for a fresh clone):** `EMAIL_HOST` is empty, so nothing could be sent.
  Confirmation is then skipped: sign up works as usual and the student is logged in straight away, so nobody gets
  locked out. A warning is printed in the server console at startup to say so. This does not depend on
  `DJANGO_DEBUG`.
- **Forcing it:** `EMAIL_CONFIRMATION_REQUIRED=1` requires confirmation even without a mail server (the email is
  then only printed in the console, so use the admin button to confirm), and `0` turns it off even with one.

## Connecting to Supabase

1. Create a project on supabase.com and keep the database password you set.
2. In the project, click Connect and copy the Session pooler connection string.
3. Paste it into `.env` as `DATABASE_URL=...` and replace the password placeholder with your real
   password. If the password has symbols like `@` or `#`, write them as `%40` and `%23`.
4. Check the connection, then create the tables:
   ```
   python manage.py db_status
   python manage.py migrate
   python manage.py seed
   ```

`db_status` shows which database the app is connected to and whether all seven PrintQ tables exist.
Any other PostgreSQL server works the same way: put its address in `DATABASE_URL`.
If `DATABASE_URL` is empty, the app uses a local SQLite file (`db.sqlite3`), whether `DJANGO_DEBUG` is 1 or 0.

Never commit `.env`. It is already listed in `.gitignore`.

## File storage

If `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` are set in `.env`, uploaded PDFs are stored in a private
Supabase Storage bucket. Otherwise they are saved in the local `private_uploads/` folder. In both cases
only operators can download the files, and only through the app.

`SUPABASE_SERVICE_KEY` can be the legacy `service_role` key (a long token starting with `eyJ`) or one of
Supabase's newer secret keys (starting with `sb_secret_`). PrintQ detects which one it is and sends it the
way Supabase expects. Create the bucket as a private bucket named in `SUPABASE_BUCKET` (default `print-files`).

## Running the tests

Before every commit, run these three and make sure they pass:

```
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

The tests run on a throwaway SQLite database and local file storage, so they never touch your Supabase
database or files. The tests for the core feature are in `orders/tests/`. The hardening tests (Project
Development 3) are in `orders/tests/test_hardening.py`, which covers the fixes, and
`orders/tests/test_access_matrix.py`, which checks pages against roles. To run one file:

```
python manage.py test orders.tests.test_hardening
```

With the server running, you can also run the smoke test, which logs in as the admin and operator
from `.env` and checks that every role reaches its own pages:

```
python scripts/smoke_test.py
```

## Continuous integration

Every push and pull request runs `.github/workflows/ci.yml` on GitHub Actions, once on SQLite and once
on PostgreSQL 16 (the same database engine as Supabase). Each run executes the test suite with DEBUG on
and again with DEBUG off, creates the tables, seeds the data, starts the server and runs the smoke test
against it, including signing up a student. The PostgreSQL run also checks that, with DEBUG off, the app
refuses to start without a secret key, and falls back to SQLite when there is no database address. The badge
at the top of this file shows the latest result. If it is red, fix the problem before pushing anything else.
A second workflow, `.github/workflows/deploy.yml`, deploys `main` to the server after CI passes, using secrets kept in a GitHub Environment (see `deploy/DEPLOY.md`). `deploy\deploy.cmd` is still there for deploying by hand.

## Error pages

PrintQ has its own pages for 400, 403, 404 and 500 errors. While `DJANGO_DEBUG=1`, Django shows its
technical pages for 404 and 500 errors instead. To see PrintQ's pages on your own computer, set
`DJANGO_DEBUG=0` and a private `DJANGO_SECRET_KEY` (with no `DATABASE_URL`, the local SQLite file is used),
then run `python manage.py collectstatic` before `python manage.py runserver`. The deployed site runs with
DEBUG off.

## Project structure

```
config/      settings and main URLs
accounts/    users, roles, login, profile, admin pages
catalog/     shop and print rates, seed and db_status commands
orders/      orders, uploads, pricing, queue, dashboards, search, QR code and scanner
templates/   HTML templates
static/      CSS, JavaScript and vendored libraries (Bootstrap, jsQR)
```

## Branches

`main` holds stable code only; do not commit to it directly. `develop` is the integration branch. Work
is done on branches created from `develop`: `feature/<name>` for features, `fix/<issue>` for bug fixes,
`hardening/<area>` for hardening and `test/<area>` for tests. Each is merged into `develop` with a pull
request, and `develop` is merged into `main` with a pull request when an increment is done. Merged
branches are kept.

## Business rules

The business rules are enforced here:

- In the database, with CHECK, UNIQUE and foreign key constraints: unique emails and tracking codes,
  allowed roles and statuses, file size, copies, page count and prices.
- In the forms and models: PDF files only, with size, page and copy limits, notes length, phone number
  format and number ranges.
- In the code (`orders/services.py`): locking the price when an order is placed, creating only one order
  from a draft, allowing only the student who placed a pending order to cancel it, saving a log entry for
  every status change, and deleting uploads that are not confirmed within 24 hours (at the next upload).

## Progress

- [x] Project setup and database schema
- [x] Account feature: registration, login and logout, role dashboards, user profile
- [x] Admin role
- [x] PDF upload, price review and order placement
- [x] Order queue and tracking
- [x] Edit notes on a pending order
- [x] Search and filters
- [x] Optional QR code and operator QR scanner (live camera checked on a phone)
- [x] Hardening: validation, access control, error pages, data integrity and automated tests
- [x] Clean-up of uploads that never become orders
- [x] Reports of finished orders by day, week, month and year
- [ ] Clean-up of files from completed orders
