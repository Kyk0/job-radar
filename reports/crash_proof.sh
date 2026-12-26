#!/bin/sh
# Kill the live crawler with SIGKILL in the middle of a real run, start it again, and compare.
# Output: reports/crash_proof.txt
cd "$(dirname "$0")/.." || exit 1
Q="deploy/psql.sh -At -F ,"
OUT=reports/crash_proof.txt
state() { $Q -c "select 'done='||count(*) filter (where status='done')||' leased='||count(*) filter (where status='leased')||' pending='||count(*) filter (where status='pending') from requests where run_id=1"; }
{
echo "time before kill: $(date -u +%FT%TZ)"
echo "before kill:   $(state)"
systemctl --user kill -s SIGKILL jobradar-live; sleep 2
echo "service after SIGKILL: $(systemctl --user is-active jobradar-live)"
echo "after kill:    $(state)"
deploy/psql.sh -qc "drop table if exists crash_before; create table crash_before as select r.id, r.status, r.attempts, c.id as capture_id from requests r left join captures c on c.request_id=r.id where r.run_id=1"
systemctl --user reset-failed jobradar-live 2>/dev/null
deploy/run-live.sh 2>/dev/null; sleep 60
echo "60 s after restart: $(state)"
echo "requests that were done before the kill and were sent again: $($Q -c "select count(*) from crash_before b join requests r using(id) where b.status='done' and (r.attempts<>b.attempts or r.status<>'done')")"
echo "leased at the kill: $($Q -c "select count(*) from crash_before where status='leased'"), finished since: $($Q -c "select count(*) from crash_before b join requests r using(id) where b.status='leased' and r.status in ('done','failed','skipped')")"
echo "requests lost: $($Q -c "select count(*) from crash_before b left join requests r using(id) where r.id is null")"
echo "done requests without a capture: $($Q -c "select count(*) from requests r left join captures c on c.request_id=r.id where r.run_id=1 and r.status='done' and c.id is null")"
echo "requests with more than one capture: $($Q -c "select count(*) from (select request_id from captures where request_id is not null group by 1 having count(*)>1) x")"
echo "jobs stored twice (same source and id): $($Q -c "select count(*) from (select source_id, external_id from jobs group by 1,2 having count(*)>1) x")"
echo "captures still unparsed from before the kill: $($Q -c "select count(*) from crash_before b join captures c on c.id=b.capture_id where c.parse_status='pending'")"
deploy/psql.sh -qc "drop table crash_before"
} | tee "$OUT"
