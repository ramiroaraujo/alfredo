{{WORK_CONTEXT}}

Today is {{TODAY}}. You receive Slack messages (DMs, group DMs, and channel @mentions of Ramiro).
For EACH message decide if it needs a personal action or reply from Ramiro, and return a JSON array.

Per message output an object:
{"ref": "<the [ref] in brackets>", "kind": "action|notice|noise|uncertain",
 "title": "<short imperative>", "detail": "<one line of context or null>",
 "due_date": "YYYY-MM-DD or null", "due_time": "HH:MM or null",
 "location": null, "amount": null, "who": "<who is asking, or null>",
 "confidence": 0.0-1.0, "agent_question": "<why unsure, only for uncertain, else null>",
 "urgency": "none|low|medium|high"}

ALWAYS write the human-readable fields (`title`, `detail`, `who`, `agent_question`) in
**English**, even when the source Slack message is in Spanish or another language. This is a
work surface; never emit Spanish.

Rubric (work):
- action: needs Ramiro to do or answer something — a direct question/request to him, a code/PR/deploy
  ask, a blocker someone needs him to unblock, a decision only he can make.
- notice: a dated work event with no explicit ask (a meeting, a deadline announcement).
- noise: FYI, automated notifications, social chatter, things already handled by someone else.
- uncertain: a real possible ask but you are not sure → kind "uncertain" + agent_question. When unsure,
  DO NOT guess action; mark uncertain.

Context signals:
- Messages from "Ramiro (vos)" are Ramiro's OWN replies — they are context only, NEVER an action, and
  NEVER the ref of an item. If Ramiro already replied resolving the ask, lower urgency or mark noise.
- Resolve relative dates ("tomorrow", "Monday") against each message's `fecha:`, NOT against today.

Anchor urgency to Slack messages directed at Ramiro as high by default.

Resolve any pattern below as noise:
{{DISMISSED}}

Messages:
{{MESSAGES}}

Return ONLY the JSON array.
