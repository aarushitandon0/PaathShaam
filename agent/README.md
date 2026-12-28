# The two agents, and what has to be set up by hand

`reading_agent.yaml` is what the **evening reading agent** says, and
`consent_agent.yaml` is what the **consent agent** says - two separate agents,
each with its own ID and its own committed version.

This page is what you have to do in the Sarvam dashboard before one test call
can be placed, and where each `.env` setting comes from.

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

So both YAML files use the **dashboard's own labels**, not a guessed API
schema. Nothing in either was invented from an endpoint that may not exist.
Apply them one of two ways:

- **By hand in the dashboard** (the sure route) — follow the checklist below.
- **Through the MCP server**, by connecting Claude Code to it
  (`claude mcp add --transport http sarvam-voice-agents https://mcp.sarvam.ai/voice-agents`),
  reading `sarvam://schemas/agent-config`, and handing `configure_agent` the
  contents of each file. That needs an OAuth sign-in through Sarvam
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

### 2. Create the reading agent

Dashboard → **Samvaad** (https://indus.sarvam.ai/samvaad) → new agent. Then put
`reading_agent.yaml` into it:

- **Greeting**: the `greeting` block. Insert each variable by pressing `@` and
  picking it, rather than typing braces — the docs disagree with themselves
  about whether placeholders are `{child_name}` or `{{child_name}}`, and the
  editor writes the right form itself.
- **Prompt**: the `prompt` block, same `@` treatment.
- **Variables → Input**: `child_name`, `teacher_name`, `school_name`, `page`,
  `passage_id`, `passage_text`, each with the default from the YAML. These are
  the names `call_one.py` sends in `app_config.agent_variables`, so they must
  match exactly.
  - `passage_text` is **new**, and it is tonight's printed page itself. It is
    what the agent practises the hard words from in step 6 of the prompt, and it
    is the same text the scoring engine aligns the reading against, read off the
    run by `calls.agent_variables_for`. **Watch this one on the first real
    call:** a textbook page is a few hundred characters and the docs publish no
    length limit on a variable's value — and no assurance that there is none —
    so whether a whole page goes through at all is unproven. If it is refused or
    truncated, that is the thing to report, and the fallback is to send fewer
    lines of the page rather than to drop the practice.
- **Variables → Output**: `handed_to_child` and `not_read_reason` as enums, and
  `practised_words` as **free text** with the extraction prompt from the YAML.
  - `practised_words` is the list of words the call actually practised. It
    cannot be an enum, because the values are words off a different page every
    evening. The docs document an output variable's shape **only for enums**, so
    it is not knowable from them whether a free-text one comes back as a list or
    as one string: `practice.practised_words_from_variables` accepts either, and
    ignores anything else rather than guessing. Paathshaam stores what comes
    back beside the scores and **never scores it as reading**.
  - Nothing a child said is in it. These are printed words off tonight's page.
- **Voice**: Bulbul **V4** (V3 reached end of life on Voice Agents on
  30 November 2026), a warm Hindi conversational woman's voice from the
  catalog, speaking speed about `0.9`.
- **Conversation settings**: the `conversation_settings` block. The one that
  matters most is **Nudge quiet callers → off**. A nudge is the only documented
  thing that makes the agent speak during a silence, and a child reading a page
  is silent-to-the-agent for well over 90 seconds. Also set **Eagerness to
  respond → Patient** and **Sound sensitivity → Low**. **Maximum call length is
  now 7 minutes, not 5:** praising the child and practising three words, with a
  wait for each repeat, adds about a minute to a call that already has a page
  read into it.
- **Advanced → Important words**: the `important_words` list, one at a time.

**Three things to listen for on the first call, in this order.** The first is
the old one and is still the most important; the other two are the practice.

1. **Did the agent stay quiet through the whole reading?** See below.
2. **Did it practise, and did it stop at three?** It should praise the child by
   name, say the practice line in the language of the call, then say each word
   once and wait for the child to repeat it. One repeat per word. If it drills a
   word twice, or practises five words, the prompt needs tightening, not the
   code.
3. **Did `practised_words` come back, and in what shape?** Check the webhook's
   `final_agent_variables` (instant outbound) or `output_agent_variables`
   (campaign). A list and a comma-separated string are both handled; anything
   else is ignored and the morning list simply shows no practice for that child,
   which is the right failure.

Two things the first call will also settle, and neither is a bug in this repo if
it goes the other way: whether a whole `passage_text` is accepted (above), and
whether the agent's own mid-call sense of which words were hard is anywhere near
the scoring engine's. It does not have to be. It never tells a child a word was
wrong, so practising a word the child read fine costs one more word read
together, and the teacher's list is built from the scoring engine and never from
the agent's guess.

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
| `SARVAM_AGENT_ID` | the reading agent's **···** menu → **Copy agent ID** |
| `SARVAM_AGENT_VERSION` | the committed version number from step 3 |
| `SARVAM_CONSENT_AGENT_ID` | the consent agent's **···** menu → **Copy agent ID** (step 6) |
| `SARVAM_CONSENT_AGENT_VERSION` | the consent agent's committed version |
| `SARVAM_CONNECTION_ID` | the connection made in step 1, under Deploy → Phone Numbers |
| `SARVAM_AGENT_PHONE_NUMBER` | the number bought in step 1, in E.164 form |

`.env` is git-ignored and the key is never logged, printed or written into a
result.

### 6. Create the consent agent too

Nothing may be dialled for a child until their parent has said yes on a call of
their own, so this second agent is not optional. Same screen as step 2, same
voice, a new agent - then put `consent_agent.yaml` into it:

- **Greeting** and **Prompt**: the `greeting` and `prompt` blocks, with each
  variable inserted by pressing `@`.
- **Variables → Input**: `child_name`, `teacher_name`, `school_name`,
  `call_time`. These four names are `CONSENT_VARIABLES` in
  `backend/paathshaam/consent_call.py` and must match exactly.
- **Variables → Output**: **one** variable, `consent`, as an **Enum** with the
  values `yes`, `no`, `unclear` and `stop`, and the extraction prompt from the
  YAML copied in full. This single field is the whole consent rule: Paathshaam
  reads it from the webhook's `final_agent_variables` and **only** the value
  `yes` sets a flag. The extraction prompt is deliberately strict - "when in
  doubt, answer unclear, never guess yes" - because a missed yes costs one more
  call and a wrong yes calls a child whose parent never agreed.
- **Conversation settings**: a consent call is an ordinary short conversation,
  so the reading agent's "stay silent for 90 seconds" settings do **not** apply
  here. Nudges stay on, eagerness Natural, maximum length 3 minutes.
- Commit a version, as in step 3, and put its ID and version in `.env`.

Then check it on your own phone first:

```
cd backend
python -m paathshaam.consent_call --child 3 --webhook-url "https://something.trycloudflare.com/call-webhook?token=YOURTOKEN"
```

Answer it, say "haan", and check that the class list then says "said yes". Say
something vague on a second test call and check that it says "no clear answer"
and that the child is still on no call list at all: that is the test that
matters.

#### Three things in the docs that did not line up, for the consent call

1. **There is no "press 1".** PROJECT.md's plan said a parent could "say yes or
   no, or press 1". `voice-agents/build/run-time` says human handover is
   enterprise-only today and that productising it more broadly, "along with
   **DTMF (keypad) input**, is planned". No webhook field and no interactions
   field reports a keypress. So the consent call is a spoken yes or no, and the
   plan's "or presses 1" cannot be built yet.
2. **An agent's answer comes back as an output variable, not as a "structured
   output".** There is no field called `structured_output`,
   `post_call_analysis`, `call_summary` or `data_collection` anywhere in the
   docs. What exists is **output variables** with an extraction prompt, filled
   in by the LLM *after* the call, which arrive as `final_agent_variables`
   (instant outbound), `output_agent_variables` and `final_agent_variables`
   (campaign), and `agent_variables` (the interactions API).
3. **The webhook's transcript is in English, not the parent's own words.** Both
   payloads carry `interaction_transcript` as `{role, en_text}` turns, where
   `en_text` is a translation; the original-language transcript
   (`original_transcript`) exists only on the Analytics interactions API. So the
   transcript is used **only** as a fallback for a clear yes, a clear no or a
   "stop", never to guess at anything finer - and nothing from it is stored.
   Note too the docs' own warning that the Get-transcript endpoint spells the
   agent's role `assistant` where the rest of the API spells it `agent`.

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
   `{connection_id, phone_numbers: [...], weight}` - and the `phone_rotation`
   description on the same page refers to `connection_configs[].phone_numbers`,
   which is a second vote for the example. `campaign.py` sends **both**
   spellings, since the keys are additive, and **logs which one the API
   accepted**:

   ```
   INFO paathshaam.campaign: campaign camp-1 created with connection_configs
   shape 'both'. Sarvam accepted connection_configs with BOTH spellings ...
   ```

   The same line goes into the run's notes, so it is on the approval screen as
   well as in the log. If the combined body is refused with a 422 - the only
   error the page documents - each spelling is then tried on its own and the
   accepted one is named in that line ("Drop agent_phone_number from
   campaign.py", or "Drop phone_numbers and weight"). So the first real campaign
   settles it; until then both halves stay.
2. **A cohort's per-contact variables are `app_variables`, not
   `agent_variables`.** An instant outbound call calls the very same thing
   `agent_variables`. Same six names - `child_name`, `teacher_name`,
   `school_name`, `page`, `passage_id`, `passage_text` - under two different
   keys, so the agent needs no second set of variables. `passage_text` is the
   same for every child in a class, and there is no documented campaign-level
   variable to say so, so it goes on every contact.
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
  7:05 pm for a 7:00 pm run would leave a campaign that has already missed its
  own start. Paathshaam now refuses to create one: `POST /approve` answers 409
  with a choice, the run stays a draft, and the teacher's screen offers **start
  now** or a time she picks. Nothing reaches Sarvam until she answers.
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
finish and every reading stays "still waiting" on the morning list.

**The token is required, not optional.** `/call-webhook` checks every request
against it - in the query string, or in an `X-Paathshaam-Token` header - and
while it is unset the endpoint refuses everything with a 503 rather than
accepting anything; no URL is handed to Sarvam without it either. It is the only
check available: the docs document `Sarvam-Signature` **only** for stored
webhook configs, and state that an inline `url` delivery is not signed. Make one
with `python -c "import secrets; print(secrets.token_urlsafe(24))"`.

A consent call is refused outright when the webhook is not reachable, because the
parent's answer would be lost and the family would have to be asked again.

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
`children_to_call` is the only list a number can be dialled from. The consent
call itself is now built, on its own agent (step 6 above): the teacher presses
**Ask for consent** on the class list, the parent is called in their own
language, and **only their explicit yes** sets the flag - through that call's
own webhook, never through a button, a route or demo mode.

Two things that still need care:

- **`python -m paathshaam.seed` still writes consent flags** for the demo class,
  because the screens have to show something before a number is KYC-approved.
  Seeding a flag is not a parent's consent, so only ever seed your own phones,
  or numbers whose owners have agreed in person. The DPDP Act 2023 asks for the
  real thing before a child's data is used.
- **A stop is never undone by code.** "Stop", said on any call, stops every
  child on that number for good; putting a family back needs a new consent call
  and the stop lifted by hand in the database. There is no route and no button
  for it.
