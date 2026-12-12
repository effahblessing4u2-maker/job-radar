# Job Radar

Checks remote VA, EA, operations, admin and support roles every 30 minutes. Each batch of new roles opens a GitHub issue that @mentions the owner, so GitHub emails you and pushes to the GitHub mobile app. No secrets needed. Telegram and email are optional extras.

Sources: 20four7VA (Breezy), CrewBloom, Pavago, Pearl Talent, FreedUp, Impact Clients, QuickTeam, ReWorks and more (Workable), Assist World (Lever), Crisp Recruit and Extenteam (Greenhouse), Rwazi (Ashby), Remote Latinos, Remote4Africa, Himalayas, We Work Remotely, Jobicy and RemoteOK.

LinkedIn (public job search, every 3 hours, past 24 hours): only roles that list Ghana, an African country or region (or EMEA), or contract roles. Remote alone is not enough, since it usually means US-only. Indeed blocks automated servers, so the nightly application task searches Indeed from Blessing's Mac with the same rule.

## Setup (about 10 minutes)

1. **Telegram bot.** In Telegram, message @BotFather, send `/newbot`, pick a name, and copy the token it gives you. Then send any message to your new bot, open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy the number after `"chat":{"id":`.
2. **Repo.** On GitHub, create a new **public** repository called `job-radar` (public = unlimited free Actions minutes; it holds only job links, nothing personal). Upload every file from this folder, keeping the folder structure (`.github/workflows/scan.yml` must keep its path).
3. **Secrets.** Repo > Settings > Secrets and variables > Actions > New repository secret:
   - `TELEGRAM_BOT_TOKEN`: the token from step 1
   - `TELEGRAM_CHAT_ID`: the number from step 1
   - Optional email instead of, or as well as, Telegram: `SMTP_USER` (your Gmail), `SMTP_APP_PASSWORD` (a Google app password), `ALERT_EMAIL_TO`.
4. **Turn it on.** Actions tab > enable workflows > Job Radar > Run workflow. The first run only records what is already open (no alerts). From the next run on, you get only new roles.

## Changing what it watches

Edit the lists at the top of `scanner/scan.py`:
- Add an agency: put the slug from its careers link in `WORKABLE`, `LEVER`, `GREENHOUSE`, `ASHBY` or `BREEZY`.
- Change which titles count: `INCLUDE` and `EXCLUDE`.

Every alert is also saved to `data/jobs.csv`, which Claude reads to add the roles to your tracker.

## Daily company sweep

`.github/workflows/company-sweep.yml` runs `scanner/sweep.py` once a day (05:17 UTC). It checks every company careers page in `data/companies.csv` (about 32,000 boards on Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Recruitee, Personio, Teamtailor, BambooHR, Breezy, Pinpoint and Rippling), plus the companies in `data/probe_names.txt`, whose careers systems it looks up once.

Every role must pass four checks: remote and open to Worldwide / Africa-Ghana / UK-Europe-EMEA (or region not stated; agencies are kept whatever region they list), posted within 21 days and not senior, pay recorded when published, and the link goes to the company's own careers page. New matches go to `data/company_roles.csv` (full detail) and `data/jobs.csv` (the feed the scheduled tasks read), and a GitHub issue lists them.

Company list sources: StoreSignal ATS job boards directory (https://github.com/storesignalhq/ats-job-boards, CC BY 4.0), datakit457/ats-company-slugs, ConorsCode/open-jobs-data (MIT), remoteintech/remote-jobs, and Blessing's own tracker.
