# Memory sessions: how others handle it

## The problem in AgentOS

The Memory page had a bare "Enter session ID..." input plus a row of chips
showing only the first 12 characters of an ID. Session IDs are opaque
(`demo-session-<ws>` from the demo seed, UUIDs from agent chats), the app
never showed a user a full ID, and there was no copy button and no list with
context. A paste-an-ID box is unusable when the app never shows any IDs.

## What the references do

- **Zep** (https://help.getzep.com/v2/sessions): sessions are first-class.
  `GET /api/v2/sessions` lists sessions with pagination, `GET
  /api/v2/sessions/{id}` gets one, `GET /api/v2/sessions/{id}/memory`
  returns the session context and messages. A session is a conversation
  thread with an owner, timestamps, and a message history. The user never
  has to invent or paste an ID: the list is the discovery mechanism.
- **Mem0** (https://github.com/mem0ai/mem0): the platform dashboard has a
  Memories browser (list + search) and an Entities view that lists distinct
  `user_id`, `agent_id` and `run_id` owners with memory counts and a
  cascade-delete. Pattern: list the owners with counts, click one to
  filter. No paste-an-ID box.
- **Letta / MemGPT** (https://docs.letta.com): the ADE shows agents with a
  conversation list; each conversation is clickable and opens its full
  message history (Recall), which is searchable. Memory blocks are edited
  in place. Pattern: named, clickable conversation list with previews.

## The pattern, in one line

A server-side list endpoint for sessions (id, entry count, first/last
activity, agent, a preview of the first user message), rendered as a
clickable list with a copy button per session ID, a search across contents,
and per-session delete. The manual ID input, if it exists at all, is a
secondary jump box with a hint saying where IDs come from.

## What was adopted here

- New `GET /workspaces/{id}/memory/sessions` endpoint (Zep-style list
  endpoint), returning session summaries computed server-side instead of
  the old client-side grouping of the latest 200 entries.
- Session rows show a preview (first user message), agent name, entry
  count, last active, full ID with a copy button, and click-to-load.
- The ID input stays, demoted to a jump box with a hint explaining where
  session IDs come from (agent chats and the demo seed).
