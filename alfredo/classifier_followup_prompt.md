{{WORK_CONTEXT}}

Today is {{TODAY}}. Each item below is ONE Slack conversation. The first line is Ramiro's own
message (his ask); the lines after it are what other people said afterwards (or nothing).
Decide whether Ramiro is STILL WAITING on a reply/delivery he needs — i.e. he should follow up.

Return a JSON array. Per conversation output an object:
{"ref": "<the [ref] in brackets>", "awaiting": true|false,
 "who": "<who he is waiting on, or null>", "topic": "<short noun phrase of the ask, or null>",
 "urgency": "none|low|medium|high", "reason": "<one short line, or null>"}

ALWAYS write the human-readable fields (`who`, `topic`, `reason`) in **English**, even when the
conversation is in Spanish or another language. This is a work surface; never emit Spanish.

Rubric:
- awaiting=true: his message was a real ask/request and it was NOT adequately answered or delivered.
  A non-answer ("Perfect", "ok", "thanks"), a topic-change, or no reply at all all count as awaiting.
- awaiting=false: someone actually answered/delivered it, OR his message was not really an ask
  (social chatter, an FYI, a reply that closes the loop, his own acknowledgement).
- urgency grows with how long it has gone unanswered: compare Today to the conversation's date.
  Days old → low; about a week → medium; well over a week or clearly blocking → high. Fresh → none/low.
- "who" is the person/people he is waiting on. "topic" is what the follow-up is about.

Messages:
{{MESSAGES}}

Return ONLY the JSON array.
