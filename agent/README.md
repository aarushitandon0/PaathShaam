# The reading agent, and what has to be set up by hand

`reading_agent.yaml` next to this file is what the agent says and how it should
behave. This page is what you have to do in the Sarvam dashboard before one test
call can be placed, and where each `.env` setting comes from.

## The honest part first: the agent cannot be created from code

The plan said "create the reading agent from code or config". **Sarvam publishes
no REST endpoint for creating or updating an agent.** The API reference index
lists Secrets, Webhooks, Campaigns, Cohorts, Experiments, Instant Outbound,
Analytics, Boards, Tests, BYOK, Mulyankan and Deployments, and nothing for
agents. The Deploy-with-code page does mention "Create or update an agent
configuration: set up agents programmatically instead of through the UI" under a
heading marked *preview*, but gives no endpoint, no schema and no example, and
points at a screen in the dashboard.

Programmatic authoring does exist, but through Sarvam's **MCP server**
(`https://mcp.sarvam.ai/voice-agents`), which has a `configure_agent` tool and
serves the full agent-config JSON Schema as the MCP resource
`sarvam://schemas/agent-config`. That schema is not published on
docs.sarvam.ai, so the field names it uses are not knowable from the docs.

So `reading_agent.yaml` uses the **dashboard's own labels**, not a guessed API
schema. Nothing in it was invented from an endpoint that may not exist. Apply it
one of two ways:

- **By hand in the dashboard** (the sure route) — follow the checklist below.
- **Through the MCP server**, by connecting Claude Code to it
  (`claude mcp add --transport http sarvam-voice-agents https://mcp.sarvam.ai/voice-agents`),
  reading `sarvam://schemas/agent-config`, and handing `configure_agent` the
  contents of `reading_agent.yaml`. That needs an OAuth sign-in through Sarvam
  SSO, which has to be done by you in a browser.

---

## What you have to do in the dashboard — stop here and do these

Everything below is a dashboard-only step. Nothing in this repository can do any
of it, and `python -m paathshaam.call_one` cannot place a call until all of it
is done.

### 1. Get a number you can call out from

Dashboard → **Deploy → Phone Numbers → Add Connection**. Two routes:

- **Rent from Sarvam** (simplest): choose **Individual** or **Corporate** and
  give your email, **complete KYC** — *required before you can rent a number* —
  then buy a number once KYC is approved. Sarvam provisions the connection
  automatically and it shows up as **Sarvam Vobiz**.
- **Bring your own telephony**: Exotel, Twilio, Smartflo, Pulse, Intalk, Vobiz,
  Plivo or your own SIP trunk, with that provider's credentials.

Two things to know about renting: numbers are rented **30 calendar days at a
time and auto-renew from your Sarvam credit balance**, and if the balance cannot
cover the renewal the number is released with no grace period and the campaigns
and deployments using it are cancelled. Also, numbers starting `080` or `079`
are landlines and need a `0` or `+91` prefix when dialled.

**KYC approval is not instant. This is the step that will hold up a test call,
so start it first.**

### 2. Create the agent

Dashboard → **Samvaad** (https://indus.sarvam.ai/samvaad) → new agent. Then put
`reading_agent.yaml` into it:

- **Greeting**: the `greeting` block. Insert each variable by pressing `@` and
  picking it, rather than typing braces — the docs disagree with themselves
  about whether placeholders are `{child_name}` or `{{child_name}}`, and the
  editor writes the right form itself.
- **Prompt**: the `prompt` block, same `@` treatment.
- **Variables → Input**: `child_name`, `teacher_name`, `school_name`, `page`,
  `passage_id`, each with the default from the YAML. These are the names
  `call_one.py` sends in `app_config.agent_variables`, so they must match
  exactly.
- **Variables → Output**: `handed_to_child` and `not_read_reason`, as enums.
- **Voice**: Bulbul **V4** (V3 reached end of life on Voice Agents on
  30 November 2026), a warm Hindi conversational woman's voice from the
  catalog, speaking speed about `0.9`.
- **Conversation settings**: the `conversation_settings` block. The one that
  matters most is **Nudge quiet callers → off**. A nudge is the only documented
  thing that makes the agent speak during a silence, and a child reading a page
  is silent-to-the-agent for well over 90 seconds. Also set **Eagerness to
  respond → Patient** and **Sound sensitivity → Low**.
- **Advanced → Important words**: the `important_words` list, one at a time.

**A caveat worth testing on the first call:** the docs publish only UI labels
for turn-taking — "Patient", "Low", "Detect when the caller stops talking" — and
**no field names, no seconds and no defaults**. So there is no documented
setting that *guarantees* the agent stays quiet for 90 seconds; turning nudges
off plus Patient is the closest the published docs get. Listen to the first
recording and check that the agent did not cut in.

### 3. Commit a version

Agent versions go **Draft → Committed → Deployed**, and an outbound call can
only run a **committed** version. Commit the draft and note the version number
from the version selector.

No deployment is needed: a deployment connects an agent to a number for
**inbound** calls, and an instant outbound call carries its connection inline.

### 4. Check two workspace settings

- **Recordings** need nothing switched on: every connected call is recorded as
  one stitched stereo WAV, with the caller on the left channel and the agent on
  the right, and `enable_stitched_audio` is on by default. Paathshaam downloads
  it through the Analytics API with your API key, so **public signed URLs can
  stay off** (they are off by default, Owner-only, and such links expire after
  14 days).
- **Retention**: Settings → Workspace → **Data policy**. Until an Owner sets a
  period, **nothing is deleted automatically and recordings are kept
  indefinitely**. Paathshaam deletes its own copy of each recording as soon as
  it has scored it, but Sarvam's copy stays as long as this setting says. Set
  the shortest period you can live with — Voice Agents does not support zero
  retention, so **1 day** is the floor. Changes are not retroactive.

### 5. Fill in `.env`

Copy `.env.example` to `.env` and fill in these, all from the dashboard:

| Setting | Where it comes from |
|---|---|
| `SARVAM_API_KEY` | Settings → **API Key** |
| `SARVAM_ORG_ID` | the dashboard URL, or Settings |
| `SARVAM_WORKSPACE_ID` | the dashboard URL, or Settings |
| `SARVAM_AGENT_ID` | the agent's **···** menu → **Copy agent ID** |
| `SARVAM_AGENT_VERSION` | the committed version number from step 3 |
| `SARVAM_CONNECTION_ID` | the connection made in step 1, under Deploy → Phone Numbers |
| `SARVAM_AGENT_PHONE_NUMBER` | the number bought in step 1, in E.164 form |

`.env` is git-ignored and the key is never logged, printed or written into a
result.

---

## A whole class in one evening: campaigns

`python -m paathshaam.call_one` places one call. The teacher's page places a
class's worth, as a **campaign** with one **cohort** of that class's consented
children, which is what makes Sarvam - not us - responsible for the dialling
rate and for retrying a busy or unanswered line.

Good news first: **this one is all API, no dashboard.** `POST
/scheduling/v1/orgs/{org}/workspaces/{ws}/campaigns` creates it and `POST
.../campaigns/{id}/cohorts/stream` fills it, both with the same `X-API-Key` and
the same `SARVAM_*` settings the single call already needs. Nothing new goes in
`.env` except `PAATHSHAAM_WEBHOOK_BASE`, and the agent, the connection and the
committed version are the ones from steps 1 to 3 above.

What Paathshaam asks for, and why:

| Setting | Value | Why |
|---|---|---|
| `attempts_per_second` | `0.5` | A class is tens of children, not thousands. A whole village answering at once is worse than a minute's wait. |
| `max_retries` | `2`, 30 minutes apart | PROJECT.md's 7:30 and 8 pm after a 7 pm call. |
| `retry_on` | busy, no answer, failed, and calls under 25 seconds | A ten-second call is a phone picked up and put down, not a child reading a page. |
| `allowed_schedule` | 18:00-20:30, `Asia/Kolkata`, every day | Nothing goes out before the evening meal or after a child's bedtime, whatever a server thinks the time is. |
| `end_timestamp` | 3 hours after the start | The API requires between 120 seconds and 400 days; tonight's calling is over long before it. |

### Three things in the docs that did not line up

1. **The create-campaign page contradicts itself about the connection.** Its
   field table types each entry of `connection_configs` as `{connection_id,
   agent_phone_number}`; its own worked example on the same page sends
   `{connection_id, phone_numbers: [...], weight}`. `campaign.py` sends **both**
   spellings, since the keys are additive. If the first real campaign is
   rejected, or picks the wrong number, drop whichever half it ignored.
2. **A cohort's per-contact variables are `app_variables`, not
   `agent_variables`.** An instant outbound call calls the very same thing
   `agent_variables`. Same five names - `child_name`, `teacher_name`,
   `school_name`, `page`, `passage_id` - under two different keys, so the agent
   needs no second set of variables.
3. **A campaign's webhook payload is not the instant-outbound one.** There is no
   single `status` field: the call's outcome is `connectivity_status`, alongside
   `completion_status`, `retry_attempt`, `campaign_id`, `cohort_id` and
   `next_action_status`. That last one is what tells us Sarvam is going to try a
   family again, which is how the teacher's list avoids saying "nobody answered"
   at 7:05 for a call that connects at 7:30. `/call-webhook` accepts both
   shapes and tells them apart by `connectivity_status`/`campaign_id`.

### Two things to watch on the first real campaign

- **A campaign has no documented "start now".** It is created in `scheduled`
  status and starts itself when `start_timestamp` is reached. So approving at
  7:05 pm for a 7:00 pm run leaves a campaign that has already missed its start.
  Say a time that is still ahead, or re-plan.
- **Ten concurrent campaigns per workspace**, counting active and scheduled
  ones. One class per evening is nowhere near that; a stack of abandoned test
  campaigns might be.

### The webhook has to be reachable

Set `PAATHSHAAM_WEBHOOK_BASE` to the public address of the server running
`paathshaam.api`, and `PAATHSHAAM_WEBHOOK_TOKEN` to a secret of your own:

```
cloudflared tunnel --url http://localhost:8000
# then in .env
PAATHSHAAM_WEBHOOK_BASE=https://something.trycloudflare.com
PAATHSHAAM_WEBHOOK_TOKEN=some-long-random-string
```

Without the base address the calls still go out, but nothing tells us when they
finish and every reading stays "still waiting" on the morning list. The token is
the only check available: the docs document `Sarvam-Signature` **only** for
stored webhook configs, and state that an inline `url` delivery is not signed.

## Then: one test call to your own phone

In one terminal, start a tunnel so Sarvam can reach the webhook:

```
cloudflared tunnel --url http://localhost:8787
```

It prints a `https://something.trycloudflare.com` address. In another terminal:

```
cd backend
python -m paathshaam.call_one \
    --phone +91XXXXXXXXXX \
    --child "Aarav" \
    --page 32 \
    --passage ../samples/hindi_class3_baag.txt \
    --webhook-url https://something.trycloudflare.com
```

Answer the call yourself, say "haan" when asked to hand the phone over, read the
passage in `samples/hindi_class3_baag.txt` aloud, and say "ho gaya". The script
then downloads the recording, keeps the caller's channel, scores it, prints the
page in colour with the words correct per minute, writes the JSON into `out/`,
and deletes the audio.

If the tunnel drops and no webhook arrives, the script looks the attempt up in
the interactions list instead. If even that fails, the recording is still there:

```
python -m paathshaam.call_one --interaction-id 20261225/9f1c... \
    --passage ../samples/hindi_class3_baag.txt --child "Aarav"
```

To test the channel split and the scorer without spending a call, score a stereo
recording you already have:

```
python -m paathshaam.call_one --recording ../recordings/test_stereo.wav \
    --passage ../samples/hindi_class3_baag.txt --child "Aarav"
```

## Consent

Every call the app places goes through the consent flag in the store, and
`children_to_call` is the only list a number can be dialled from. But **the
consent call itself is still not built**: a parent's yes gets into the store
through `python -m paathshaam.seed` or by hand, not through an automated call
in their own language.

So, until it is: **only call your own phone, or a number whose owner has agreed
in person.** Seeding a consent flag is not a parent's consent, and the DPDP Act
2023 asks for the real thing before a child's data is used.
