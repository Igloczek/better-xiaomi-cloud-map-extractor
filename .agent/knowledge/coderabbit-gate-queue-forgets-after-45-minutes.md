# The CodeRabbit gate forgets a waiting pull request after 45 minutes

`bun .agent/oss/bin/oss_check.ts --pr N` keeps a pull request's place in the repository's CodeRabbit
queue only while the gate is rerun for it: `oss_review.ts` drops one not rechecked for 45 minutes
(`FORGOTTEN`, playbook v1.28.0). It then queues again from the back.

The printed "recheck after <time>" can be up to an hour away, because the free review quota resets
hourly. A reset posts nothing on GitHub, so no webhook wakes the thread.

So after each "pending" answer, schedule the next gate run yourself: at the printed time, or 40
minutes after the last run if that comes first. An early run keeps the place.
This does not apply to parked pull requests, which get no gate runs
([coderabbit](../oss/topics/coderabbit.md)).

Seen on 2026-12-19 (#179: nobody reran the gate for 2.5 hours, holding up #106 and #22) and
2026-12-21 (#28: reruns 46 to 56 minutes apart lost its place three times).
