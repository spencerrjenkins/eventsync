# Setting up Google access

eventsync needs its own credentials to talk to your Google Calendar. Google has you create these
yourself. It takes about five minutes and costs nothing.

## Option A: Personal mode (recommended)

Personal mode is made for an app that only you use. It needs no verification, shows no warning
screens, and has no 7-day token expiry.

**This choice is permanent for the project, and only the Google account that creates the app can
use it.** Sign in as the account whose calendar you want filled.

1. Open the [Personal mode setup page](https://console.cloud.google.com/auth/overview/personal).
2. Accept the suggested project, or create a new one.
3. Set the application type to **Desktop app**, and create the client.
4. Download the JSON credentials file.
5. Open the [Google Calendar API page](https://console.cloud.google.com/apis/library/calendar-json.googleapis.com)
   with that project selected, and click **Enable**.
6. Save the file as `client_secret.json` next to your config file.

Google's console changes often, so the wording may differ. Google's
[setup guide](https://support.google.com/cloud/answer/15544987) has the current steps.

## Option B: a regular External app

Use this if Personal mode is unavailable to your account.

1. Create a project in the [Google Cloud console](https://console.cloud.google.com/).
2. Enable the Google Calendar API, as in step 5 above.
3. Under **Google Auth Platform**, configure the app with the audience set to **External**.
4. **Under Audience, click Publish app** to move it to **In production**.
5. Under **Clients**, create a client of type **Desktop app** and download its JSON file.
6. Save the file as `client_secret.json` next to your config file.

> **Do not skip step 4.** While a project has "Testing" status, Google expires its tokens after
> 7 days, and syncing would stop every week. If you authorized while in Testing, run
> `eventsync auth` again after publishing.

The consent screen will warn that Google hasn't verified the app. That warning is about the app you
just created yourself. Choose **Advanced**, then continue. Verification isn't needed for your own
use.

## Connect

```sh
eventsync auth
eventsync doctor
```

`eventsync auth` opens a browser. Approve the request, and the token is saved privately, readable
only by your user account.

## What access is requested

| Your config | Permission | What it allows |
|---|---|---|
| `calendar_name` (default) | `calendar.app.created` | Create calendars and manage events **on those calendars only**. It cannot see your other calendars. |
| `calendar_id` | `calendar.events.owned` | Manage events on calendars you own. |

If you switch from one to the other, run `eventsync auth` again.

To revoke access at any time, use your [Google Account's third-party connections page](https://myaccount.google.com/connections).

## Keep the credentials private

Never share or commit `client_secret.json` or `google-token.json`. The project's `.gitignore`
already excludes them.
