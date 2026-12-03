# Web shop runbook

What we have seen go wrong in the shop, how it looks on the dashboards, and what to do.

## Slow database queries
On the charts: latency goes up. errors, cpu, memory and database connection wait stay normal.
Symptoms: pages that read from the database take much longer. Error rate usually stays low.
Cause: a query got slow, often after a data change, a missing index or a busy database server.
Fix: find the slow query in the database log, add the missing index or roll back the change that made it slow.

## Connection pool exhausted
On the charts: database connection wait goes up, latency goes up, errors go up. cpu and memory stay normal.
Symptoms: requests queue up waiting for a free database connection, so the wait for a connection grows and pages get slow. Some requests give up and return 503.
Cause: something holds database connections for too long, for example a batch job or a code path that forgets to release them.
Fix: find the code path or job that holds connections and release them sooner. Raising the pool size only buys time.

## CPU overload
On the charts: cpu goes up and latency goes up. errors, memory and database connection wait stay normal.
Symptoms: the CPU of the service sits near its limit and every page gets slower, not only the ones that use the database.
Cause: a hot code path burns CPU on each request, for example a heavy loop, bad regex or expensive serialization.
Fix: profile the service, find the hot function and make it cheaper. Add more instances while you fix it.

## Memory leak
On the charts: memory goes up slowly. latency, errors, cpu and database connection wait stay normal.
Symptoms: memory use of the service climbs steadily and does not come back down. Latency and errors look fine until the process runs out of memory.
Cause: the code keeps data it no longer needs, for example a cache without a size limit.
Fix: restart the service to win time, then find what keeps growing and put a limit on it.

## Bad release
On the charts: errors go up suddenly. latency, cpu, memory and database connection wait stay normal.
Symptoms: the share of failing requests (500 errors) jumps right after a deploy, mostly on one page such as checkout. Latency and resource use look normal.
Cause: a recent release has a bug on one code path.
Fix: roll back the last release, then fix the bug and add a test for it.

## Traffic surge
On the charts: cpu goes up, latency goes up, sometimes errors go up. memory stays normal.
Symptoms: many more requests per second than usual. CPU, latency and sometimes errors rise together.
Cause: a marketing campaign, a bot or a retry storm from a client.
Fix: scale out, rate-limit the noisy client or block the bot.

## Disk full
On the charts: errors go up slowly and keep rising. cpu and memory stay normal.
Symptoms: writes start to fail, logs stop, errors rise on pages that save data.
Cause: logs or temporary files filled the disk.
Fix: free space by removing old logs, then set up log rotation and a disk alert.

## Slow external service
On the charts: latency goes up, sometimes errors go up. cpu, memory and database connection wait stay normal.
Symptoms: pages that call a payment or shipping partner get slow or time out. Our own CPU, memory and database look normal.
Cause: the partner's service is slow or down.
Fix: check the partner's status page, lower the timeout and show a friendly message or a fallback until they recover.
