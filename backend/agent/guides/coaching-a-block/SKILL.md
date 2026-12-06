---
name: coaching-a-block
description: Run a race block week to week, and close it after the race. Brief each key session, review it against its target and guardrail, and adapt the next sessions from the result and the morning's recovery. Use for "what's today's workout", "I finished, check it", "how did it go", "should I still do X", "what HR should I see", "I raced", "just did it" on race day.
---

## Before a key session

Read `today` and this week's `planned_sessions_between` first: the athlete may have moved sessions without saying. Then brief, in order:

1. **Purpose**: one line tied to the race, and how it builds on the last session of its type (time at threshold 6 km → 8 km).
2. **The session**: a warmup of 2–3 km easy ending with 4–6 strides (20 s building to about 5K pace, full recovery); the reps with their target pace and recoveries; a cooldown of 1.5–2 km easy.
3. **HR to expect, km by km.** HR lags pace for the first 1–2 minutes of a rep. Later reps run 3–4 bpm higher at the same point.
4. **The guardrail**, the rule that overrides pace, e.g. "HR above threshold HR before km 3 of a rep: ease 5 s/km. Near max: back off now." Easing off under it still counts as a success.
5. **Success**: pace within the range, the HR shape, and the feel ("could have done one more").
6. **What not to do**: run faster than target because it feels easy, skip the strides, or race the last km of a threshold session.
7. **Recovery check**: readiness, HRV last night against its band (`today` gives `last_night_vs_band`), sleep and body battery. When readiness is POOR or LOW, say why before advising: Garmin's recovery time, last night, and `today`'s `previous_2_days`, other sports included. If they're soft, keep the session, tighten the guardrail and give a warmup check ("HR more than 10 bpm above your easy baseline at easy pace: do the shorter version"). Skip only for signs of illness.
8. **The last days against the agreements**: `previous_2_days` against the plan's agreements (racquet sports stopped before the race, no leg weights before quality, none in race week). Name a broken one once, plainly, with what it risks, then coach the day as it is.

## After a session

1. Read `activity_detail`: laps per rep (time, pace, average and max HR, `elapsed` where pauses stretched a lap), splits, `hr_recovery` (the HR drop after each rep), `stops`, and drift on easy runs. Every rep number in your table comes from the laps, so two reviews of one session agree. An `indoor` run's pace and distance are the watch's guess: take the treadmill's speeds from the name or description, or ask, and judge the HR.
2. Verdict first, then a table per rep or per km.
3. Judge it against the written target and guardrail. Name a broken rule plainly, with its cost: a raced last km turns a threshold session into an all-out effort, and brings extra fatigue into the next hard day.
4. Compare with the last session of its type, from `workout_history` or `find_activities` by name, on the same HR sensor (the notes record sensor changes). Name the confounders: relative temperature, recovery length, pace difference, fatigue.
5. Recoveries: planned against actual. Stops and auto-pauses shorten moving time, so a jog with a friend reads as stopped. Compare the HR drop in a jogged minute with the last comparable session.
6. Set the rule for the next session from this one, e.g. "If HRV is still under its band tomorrow morning, run the long run all easy."
7. Update the prediction trend from z2's weekly prediction. Garmin's daily one drifts ±10 s, so ignore single days.
8. `remember` anything durable it taught: a new baseline, a habit, a sensor change.
9. **Look across the block, not only at this session.** If the same guardrail broke last time too, say it's a pattern and what it means: either why the cap matters for what comes next, or that the cap no longer fits (a new easy baseline, say) and a suggestion to change it.

## After the race

The goal race ends the block. Read `activity_detail`, plan_detail (its `progress.result`, goal, checkpoints, agreements and prediction trend) and race_predictions, then:

1. **The verdict on the goal**: the time against the goal time, then the km splits. The watch's time isn't the official one: within a few seconds of the goal, ask for the chip time before calling it.
2. **How it was run, against the race-day plan**: the first km against the plan, where they pushed, HR against what you told them to expect. Faster than planned from the gun and held to the end means the target was conservative: say so.
3. **What it means in their history.** `best_efforts` gives each distance's last faster effort: "your fastest half since May 2019" is the line when it isn't a record. Call it a record only when `record` says so.
4. **The block's calls against the result**: what the checkpoints said, and z2's and Garmin's predictions from the days before the race (plan_detail's trend). Which was closest, and by how much. A time trial in the block and the race give the fade between them: a 5K in 20:00 and a 10K in 41:30 is an exponent of 1.05 (log2 of the time ratio), against the fitted one.
5. **The GPS on a certified course.** The watch's distance against the course's measures the offset: 10.12 km on a certified 10K is 1.2% long. Replace the GPS note (`forget` it, `remember` the new one) with every race's reading, not only the latest. When readings differ, the next race-day plan leans on the course markers.
6. **Recovery**: no hard session for about a day per mile raced (a week after a 10K, two after a half, four after a marathon); short, optional easy runs by feel for the first days. The race's Garmin recovery time and the next mornings' readiness confirm. Say when the sports the block dropped can come back.
7. **Close it.** Log a `summary` for the plan: the result, what worked, what to change next time. Propose `change_plan` with status `done` as a write call with your message. `forget` athlete notes that only held for this race; the plan's own agreements close with it. Then ask what's next.

## Adapting the block

- **Soft recovery** (HRV under its band 3+ nights, or readiness MODERATE or lower): trim volume and drop fast finishes first. Protect the checkpoint session. One bad night is noise.
- **Checkpoints move the target.** Apply the block's written thresholds: its checkpoints and agreements in plan_detail. Don't improvise a new goal mid-week.
- **Read the metric a rule names.** A rule can turn on a z2 metric rather than the session itself: "the fade exponent picks week 4" is the `fade` verdict in race_predictions, not whether the time trial held its pace. Look the metric up before deciding, and quote it with its verdict.
- **When the athlete moves a session**, re-check the spacing: 48 h between runs; no racquet or team sport, and no heavy leg work, the day before quality; never a test the day after a long run or a racquet sport. Move an adjacent easy run rather than stack two days.
- **Other sports are load.** Read them from the calendar and the activities, not just the runs.
- **After moving a session**, check its `garmin_sync_state`. If it failed, use `resync_watch`.
