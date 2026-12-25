#Requires -Version 7
# Isolated regression of the release image. Never import .env or touch the normal stack.
$ErrorActionPreference = 'Stop'
$project = "repomind-smoke-" + [guid]::NewGuid().ToString('N')
$settings = @{
    COMPOSE_DISABLE_ENV_FILE = '1'
    REPOMIND_PG_PASSWORD = [guid]::NewGuid().ToString('N')
    REPOMIND_PORT = '0'
    REPOMIND_DEMO = '1'
    REPOMIND_PROVIDER = 'off'
    REPOMIND_KEYS = ''
    REPOMIND_API_KEY = ''
    REPOMIND_BASE_URL = ''
    REPOMIND_MODEL = ''
    REPOMIND_BEARER = '0'
    REPOMIND_DAILY_CALLS = '25'
    REPOMIND_WORKSPACE_LIMITS = '{"Studio":0}'
    COMPOSE_ENV_FILES = ''
}
$previous = @{}
foreach ($name in $settings.Keys) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name)
    [Environment]::SetEnvironmentVariable($name, $settings[$name])
}

function dc {
    & docker compose -p $project -f compose.yaml -f qa/compose.smoke.yaml @args
    if ($LASTEXITCODE) { throw "Compose failed: $($args[0])" }
}

function Post-Json($path, $body, $headers = @{}) {
    Invoke-RestMethod "$url$path" -Method Post -ContentType 'application/json; charset=utf-8' -Body (
        $body | ConvertTo-Json -Compress
    ) -Headers $headers -TimeoutSec 10
}

function Get-Json($path, $headers = @{}) {
    Invoke-RestMethod "$url$path" -Headers $headers -TimeoutSec 10
}

function Get-WorkbenchAsset([string]$Origin, [string]$Path) {
    # Build destinations locally. Never follow a server-supplied URL or redirect.
    if ($Origin -cnotmatch '\Ahttp://127\.0\.0\.1:[1-9][0-9]{0,4}\z' -or
        $Path -cnotmatch '\A/(?:assets/(?:index|DecisionLab)-[A-Za-z0-9_-]{1,128}\.js)?\z') {
        throw 'Unexpected workbench location'
    }
    $uri = [uri]($Origin + $Path)
    $reply = Invoke-WebRequest -Uri $uri -NoProxy -MaximumRedirection 0 -TimeoutSec 10 -ErrorAction Stop
    if ($reply.StatusCode -ne 200 -or $reply.BaseResponse.RequestMessage.RequestUri.AbsoluteUri -cne $uri.AbsoluteUri) {
        throw 'Unexpected workbench response'
    }
    $mime = ([string]$reply.Headers['Content-Type']).Split(';')[0].Trim()
    if (($Path -eq '/' -and $mime -ne 'text/html') -or
        ($Path -ne '/' -and $mime -notin 'application/javascript','text/javascript','application/x-javascript')) {
        throw 'Unexpected workbench content type'
    }
    if ($reply.Content -is [byte[]]) { return [Text.Encoding]::UTF8.GetString($reply.Content) }
    return $reply.Content
}

function Assert-DecisionChunk([string]$Origin, $Exercise) {
    $html = Get-WorkbenchAsset $Origin '/'
    if ($html -cnotmatch 'id="root"' -or $html -match '<base\b') { throw 'Unexpected workbench page' }
    $entries = [regex]::Matches($html, '<script\s+type="module"(?:\s+crossorigin)?\s+src="(/assets/index-[A-Za-z0-9_-]+\.js)"\s*>\s*</script>')
    if ($entries.Count -ne 1) { throw 'Expected one workbench module entry' }
    $entry = Get-WorkbenchAsset $Origin $entries[0].Groups[1].Value

    # Require a direct Vite lazy import, not a filename somewhere in a preload list.
    $links = [regex]::Matches($entry, '=>\s*import\s*\(\s*(["''`])([^"''`\r\n]*DecisionLab[^"''`\r\n]*)\1\s*\)')
    if ($links.Count -ne 1) { throw 'Expected one DecisionLab lazy import in the served entry' }
    $asset = [regex]::Match($links[0].Groups[2].Value, '\A(?:\./|/assets/)(DecisionLab-[A-Za-z0-9_-]{1,128}\.js)\z')
    if (!$asset.Success) { throw 'Unexpected DecisionLab module location' }
    $chunk = Get-WorkbenchAsset $Origin ('/assets/' + $asset.Groups[1].Value)

    if ($Exercise.cases.Count -ne 5) { throw 'Missing review exercises' }
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    foreach ($challenge in $Exercise.cases) {
        if ($challenge.choices.Count -ne 2) { throw 'Missing decision counterfactual' }
        foreach ($choice in $challenge.choices) {
            $hash = $choice.patch_sha256
            if ($hash -isnot [string] -or $hash -cnotmatch '\A[a-f0-9]{64}\z' -or
                !$seen.Add($hash) -or !$chunk.Contains($hash)) { throw 'Stale or duplicate exercise in DecisionLab' }
        }
    }
    if ($seen.Count -ne 10) { throw 'Expected ten recorded exercise patch digests' }
}

Push-Location (Split-Path $PSScriptRoot -Parent)
try {
    dc up --no-build --pull never -d --wait --wait-timeout 100
    $address = dc port api 8765
    if ($address -notmatch '^127\.0\.0\.1:\d+$') { throw 'Expected loopback-only API' }
    $url = "http://$address"
    $exercise = Get-Content -LiteralPath 'web/src/decision-lab.json' -Raw -Encoding utf8 | ConvertFrom-Json
    Assert-DecisionChunk $url $exercise
    Write-Output 'OK: all 10 recorded exercise patch digests present in linked DecisionLab chunk'
    $report = Invoke-WebRequest "$url/agentbench-openai.html" -TimeoutSec 10
    $expected = [IO.File]::ReadAllText((Resolve-Path -LiteralPath 'web/public/agentbench-openai.html'))
    if ($report.Content -cne $expected) { throw 'Embedded benchmark does not match the verified snapshot' }
    Write-Output 'OK: API serves the checked-in offline benchmark report'
    $quota = Get-Json '/api/quota'
    if ($quota.limit -ne 0 -or !$quota.exhausted -or $quota.used -ne 0) { throw 'Quota override not applied' }
    Write-Output 'OK: workspace override of zero does not block the local demo'
    $seed = (Get-Json '/api/tasks')[0]
    $blind = @{repo_id=$seed.repo_id;prompt='Inspect discount_for';context_digest=('a' * 64)}
    $tryDemo = Invoke-WebRequest "$url/api/context/coverage" -Method Post -ContentType 'application/json' -Body (
        $blind | ConvertTo-Json -Compress
    ) -TimeoutSec 10 -SkipHttpErrorCheck
    $tryReview = Invoke-WebRequest "$url/api/context/coverage" -Headers @{'X-Demo-Role'='reviewer'} -Method Post -ContentType 'application/json' -Body (
        $blind | ConvertTo-Json -Compress
    ) -TimeoutSec 10 -SkipHttpErrorCheck
    if ($tryDemo.StatusCode -ne 409 -or $tryReview.StatusCode -ne 403 -or (Get-Json '/api/tasks').Count -ne 1) {
        throw 'Coverage must require an enabled remote workspace and a developer'
    }
    Write-Output 'OK: coverage preflight refuses disabled remote mode and reviewer, no task created'
    $ranking = Invoke-WebRequest "$url/retrieval-lab.html" -TimeoutSec 10
    $expectedRanking = [IO.File]::ReadAllText((Resolve-Path -LiteralPath 'web/public/retrieval-lab.html'))
    if ($ranking.Content -cne $expectedRanking) { throw 'Packaged ranking report differs' }
    $endpoint = '/api/repos/' + $seed.repo_id + '/search/diagnose'
    $full = Post-Json $endpoint @{query='discount_for';mode='full'}
    $lexical = Post-Json $endpoint @{query='discount_for';mode='lexical'}
    $direct = Post-Json $endpoint @{query='discount_for';mode='body'}
    if (!$full.results[0].exact -or $full.results[0].symbol -ne 'discount_for' -or
        $full.matched -le $lexical.matched -or !$full.results[1].via -or
        ($direct.results | Where-Object { $_.graph -ne 0 -or $_.exact })) { throw 'Bad rank explanation' }
    Write-Output 'OK: full vs lexical vs body, ranking report and one-hop evidence'
    $lab = Invoke-WebRequest "$url/identifier-lab.html" -TimeoutSec 10
    $frozen = [IO.File]::ReadAllText((Resolve-Path -LiteralPath 'web/public/identifier-lab.html'))
    $typo = Post-Json $endpoint @{query='discunt_for';mode='identifier'}
    $combined = Post-Json $endpoint @{query='discountfor';mode='identifier'}
    $hit = $typo.results[0]
    if ($lab.Content -cne $frozen -or $hit.symbol -ne 'discount_for' -or
        $hit.alignment.rule -ne 'typo' -or $hit.identifier -ne 4 -or
        $combined.results[0].alignment.rule -ne 'compact' -or $full.results[0].alignment -or
        [Math]::Abs($hit.score - $hit.direct - $hit.graph - $hit.identifier) -gt 0.00000001) {
        throw 'Identifier evidence or offline report differs'
    }
    Write-Output 'OK: identifier typo, compact, score decomposition and packaged report'
    $body = @{mode='demo';repo_id=$seed.repo_id;prompt=$seed.prompt}

    # Hold the consumer while testing deterministic cancellation and retry admission.
    dc pause worker
    try {
        $parent = Post-Json '/api/tasks' $body @{'Idempotency-Key'=[guid]::NewGuid().ToString('N')}
        $origin = "/api/tasks/$($parent.id)"
        $stop = Post-Json "$origin/cancel" @{reason='plan changed'}
        if ($stop.status -ne 'cancelled' -or $stop.diagnosis.code -ne 'cancelled') { throw 'Cancellation failed' }
        $key = @{'Idempotency-Key'=[guid]::NewGuid().ToString('N')}
        $queued = Post-Json "$origin/retry" @{} $key
        $repeat = Post-Json "$origin/retry" @{} $key
        if ($queued.retry_of -ne $parent.id -or $queued.status -ne 'queued' -or $queued.id -ne $repeat.id) {
            throw 'Retry not idempotent'
        }
    } finally {
        dc unpause worker
    }

    $path = "/api/tasks/$($queued.id)"
    for ($i=0; $i -lt 25; $i++) {
        $task = Get-Json $path
        if ($task.status -eq 'pending_review') { break }
        Start-Sleep -Milliseconds 500
    }
    if ($task.status -ne 'pending_review') { throw 'Queue did not drain' }
    $previousTask = Get-Json $origin
    if ($previousTask.status -ne 'cancelled' -or $previousTask.retry_id -ne $task.id -or $task.retry_of -ne $parent.id) {
        throw 'Lineage mismatch'
    }
    Write-Output 'OK: paused worker -> cancelled -> idempotent retry -> resumed worker -> immutable original'
    $impact = Get-Json "$path/impact"
    if ($impact.affected[0].path -ne 'shop/checkout.py' -or $impact.tests[0] -ne 'tests/test_checkout.py') {
        throw 'Task impact missing'
    }

    $repo = "/api/repos/$($seed.repo_id)"
    $orders = Get-Json "$repo/impact?path=shop%2Forders.py"
    if ($orders.affected.Count -ne 5) { throw 'Repository impact mismatch' }
    $head = Post-Json "$repo/example" @{}
    $pair = "base=$($seed.repo_id)&head=$($head.id)"
    $delta = Get-Json "/api/compare?$pair"
    if ($delta.counts.renamed -ne 1 -or $delta.changes.Count -ne 5) { throw 'Compare counts mismatch' }
    $imports = Get-Json "/api/compare/dependencies?$pair"
    if ($imports.renamed -ne 1 -or $imports.added.edge_count -ne 1 -or
        $imports.removed.edge_count -ne 0 -or $imports.added.pair_count -ne 0 -or
        $imports.removed.pair_count -ne 0 -or
        $imports.added.edges[0].source -cne 'shop/pricing.py' -or
        $imports.added.edges[0].target -cne 'shop/promotion.py') {
        throw 'Dependency change did not account for a pure test-file rename'
    }
    $reverse = Get-Json "/api/compare/dependencies?base=$($head.id)&head=$($seed.repo_id)" @{'X-Demo-Role'='reviewer'}
    if ($reverse.removed.edge_count -ne 1 -or $reverse.added.edge_count -ne 0 -or
        $reverse.removed.edges[0].target -cne 'shop/promotion.py') { throw 'Reversed dependency changes differ' }
    Write-Output 'OK: bidirectional static imports, renamed test aligned, no new cycle'
    $preview = Get-Json ("/api/compare/diff?" + $pair + "&path=shop%2Fpricing.py")
    if (!$preview.diff.Contains('shop.promotion')) { throw 'Compare diff mismatch' }
    $archive = Invoke-WebRequest "$url/api/compare/report?$pair" -TimeoutSec 10
    if ($archive.RawContentLength -lt 1500) { throw 'Missing comparison report' }

    $reviewer = @{'X-Demo-Role'='reviewer'}
    $first = Get-Json '/api/inbox?kind=review&limit=1' $reviewer
    $second = Get-Json ("/api/inbox?kind=review&limit=1&cursor=" + $first.next_cursor) $reviewer
    if ($first.counts.review -ne 2 -or $first.items[0].task_id -ne $seed.id -or
        $second.items[0].task_id -ne $queued.id -or $second.next_cursor) { throw 'Inbox cursor mismatch' }
    $start = Get-Json "$path/threads"
    if ($start.revision -ne 0 -or $start.threads.Count -ne 0) { throw 'Unexpected review history' }
    $replayScope = Invoke-WebRequest "$url$path/attempts" -Headers $reviewer -SkipHttpErrorCheck -TimeoutSec 10
    if ($replayScope.StatusCode -ne 409) { throw 'Demo must never claim a registered model request' }
    Write-Output 'OK: HTTP 409 for demo request registration history'
    $proposal = Get-Json "$path/dependencies" $reviewer
    if ($proposal.task_id -ne $task.id -or $proposal.repo_id -ne $task.repo_id -or
        $proposal.patch_sha256 -cne $start.patch_sha256 -or
        $proposal.candidate_revision -cnotmatch '^[a-f0-9]{64}$' -or
        ($proposal.changed -join ',') -cne 'shop/pricing.py,tests/test_checkout.py' -or
        $proposal.added.edge_count -ne 0 -or $proposal.removed.edge_count -ne 0 -or
        (Get-Json "$path/snapshot").repo) {
        throw 'Pending proposal inspection must match the two changed paths without deriving a snapshot'
    }
    $testAudit = Get-Json "$path/test-changes" $reviewer
    if ($testAudit.task_id -ne $task.id -or $testAudit.patch_sha256 -cne $start.patch_sha256 -or
        $testAudit.candidate_revision -cne $proposal.candidate_revision -or
        $testAudit.items.Count -ne 4 -or $testAudit.unparsed.Count -or $testAudit.omitted -or
        @($testAudit.items | Where-Object { $_.before -or $_.after.assertions -ne 1 -or $_.signals.Count }).Count) {
        throw 'Expected four new test functions bound to the reviewed candidate'
    }
    Write-Output 'OK: test change review, four new functions bound to the same patch'
    $callsAudit = Get-Json "$path/call-impact" $reviewer
    if ($callsAudit.task_id -ne $task.id -or $callsAudit.patch_sha256 -cne $start.patch_sha256 -or
        $callsAudit.candidate_revision -cne $proposal.candidate_revision -or
        $callsAudit.items.Count -or $callsAudit.unparsed.Count -or $callsAudit.omitted) {
        throw 'Pure logic and new tests must not appear as changed public signatures'
    }
    Write-Output 'OK: public call shapes unchanged, candidate and patch match'
    $issue = Post-Json "$path/threads" @{
        path='shop/pricing.py';side='new';line=7;body='Boundary coverage?'
        patch_sha256=$start.patch_sha256;revision=0
    } $reviewer
    $item = "$path/threads/" + $issue.threads[0].id
    $blocked = Invoke-WebRequest "$url$path/review" -Method Post -ContentType 'application/json' -Headers $reviewer -Body (
        @{decision='approve';comment='Must be blocked';thread_revision=1} | ConvertTo-Json -Compress
    ) -TimeoutSec 10 -SkipHttpErrorCheck
    if ($blocked.StatusCode -ne 409) { throw 'Review with a pending thread should fail' }
    $mine = Get-Json ("/api/inbox?repo_id=" + $seed.repo_id)
    if ($mine.counts.reply -ne 1 -or $mine.items[0].thread_id -ne $issue.threads[0].id -or
        (Get-Json '/api/inbox' $reviewer).counts.review -ne 1) { throw 'Missing author inbox item' }
    $answer = Post-Json "$item/reply" @{
        patch_sha256=$start.patch_sha256;revision=$issue.revision;body='Threshold test included.'
    }
    $responded = Get-Json '/api/inbox?kind=resolve' $reviewer
    if ($responded.items[0].thread_id -ne $issue.threads[0].id -or $responded.counts.resolve -ne 1 -or
        (Get-Json '/api/inbox').items.Count) { throw 'Reviewer inbox transition failed' }
    $done = Post-Json "$item/resolve" @{patch_sha256=$start.patch_sha256;revision=$answer.revision} $reviewer
    if ($done.revision -ne 3 -or !$done.threads[0].resolved_by) { throw 'Resolution missing' }
    $review = Post-Json "$path/review" @{
        decision='approve';comment='Reviewed sample changes.';thread_revision=$done.revision
    } $reviewer
    if ($review.review.thread_revision -ne 3) { throw 'Missing approval revision' }
    Write-Output 'OK: PostgreSQL -> blocking line -> HTTP 409 -> reply -> resolve -> version-bound approval'
    if ($review.status -ne 'approved' -or $review.retry_of -ne $parent.id) { throw 'Review failed' }
    $confirm = @{base_revision=$review.review.base_revision;patch_sha256=$review.review.patch_sha256}
    $receipt = Get-Json "$path/evidence"
    if ($receipt.status -ne 'replay' -or $receipt.patch_sha256 -ne $confirm.patch_sha256 -or
        $receipt.revision -ne $confirm.base_revision -or $receipt.windows.Count -ne 2 -or
        $receipt.hunks.Count -ne 3 -or $receipt.attempts -ne 1 -or
        ($receipt.hunks | Where-Object { $_.edit_coverage -ne 'full' })) {
        throw 'Coverage report failed to reconcile approved changes with worker evidence'
    }
    Write-Output 'OK: three review hunks bound to two replay windows and the approved patch'
    $refs = Get-Json "$path/references" $reviewer
    if ($refs.status -ne 'replay' -or $refs.patch_sha256 -ne $confirm.patch_sha256 -or
        $refs.revision -ne $confirm.base_revision -or $refs.items.Count -ne 0 -or
        $refs.stages.Count -ne 2 -or $refs.stages[0].stage -ne 'planning' -or
        $refs.stages[1].stage -ne 'edit' -or $refs.stages[0].seq -ne $refs.stages[1].seq) {
        throw 'Unexpected prompt references or fabricated model events'
    }
    Write-Output 'OK: reference review uses one replay event, no fabricated identifiers'
    $afterApproval = Get-Json "$path/dependencies"
    if ($afterApproval.candidate_revision -cne $proposal.candidate_revision -or
        $proposal.revision -cne $confirm.base_revision -or
        $afterApproval.patch_sha256 -cne $confirm.patch_sha256 -or (Get-Json "$path/snapshot").repo) {
        throw 'Proposal binding changed after review or unexpectedly materialized a snapshot'
    }
    $created = Post-Json "$path/snapshot" $confirm
    $again = Post-Json "$path/snapshot" $confirm
    $derived = $created.repo.id
    if (!$derived -or $derived -eq $queued.repo_id -or $derived -ne $again.repo.id -or
        $created.repo.sample -or $created.derivation.changed_paths.Count -ne 2) {
        throw 'Expected a distinct review-bound snapshot and stable replay'
    }
    if ($created.repo.revision -cne $proposal.candidate_revision) {
        throw 'Approved snapshot does not match the candidate inspected before review'
    }
    Write-Output 'OK: pre-review candidate digest matches approved snapshot after discussion'
    $descendant = Get-Json "/api/repos/$derived/lineage"
    $branch = Get-Json "/api/repos/$($queued.repo_id)/lineage"
    $resultDiff = Get-Json "/api/compare?base=$($queued.repo_id)&head=$derived"
    if ($descendant.ancestors[0].task_id -ne $queued.id -or
        $branch.children[0].head_id -ne $derived -or $resultDiff.counts.modified -ne 2) {
        throw 'Snapshot lineage or resulting diff mismatch'
    }
    Write-Output 'OK: materialized immutable snapshot, lineage in both directions and stable replay'
    $trial = Post-Json "$path/transplant/preview" ($confirm + @{
        target_id=$created.repo.id;target_revision=$created.repo.revision
    }) $reviewer
    $collision = Post-Json "$path/transplant/preview" ($confirm + @{
        target_id=$head.id;target_revision=$head.revision
    })
    if ($trial.status -ne 'already_applied' -or $trial.diff -or $trial.result_revision -or
        $collision.status -ne 'conflict' -or $collision.result_revision -or $collision.diff -or
        $collision.files.Count -ne 2 -or (Get-Json "$path/snapshot").repo.id -ne $derived) {
        throw 'Transplant preview did not preserve conflicts and the approved result'
    }
    Write-Output 'OK: read-only transplant reports both existing changes and conflicts without partial patches'
    if ((Get-Json '/api/quota').used -ne 0) { throw 'Local replay charged quota' }
    $metrics = Get-Json '/api/insights?mode=demo&days=1'
    if ($metrics.total -ne 3 -or $metrics.retries -ne 1 -or $metrics.usage.calls -ne 0 -or
        $metrics.statuses.approved -ne 1 -or $metrics.statuses.cancelled -ne 1 -or
        $metrics.latency.execution.count -ne 1) { throw 'Worker aggregate differs from real task history' }
    $statistics = Invoke-WebRequest "$url/api/insights/report?days=1&mode=demo" -TimeoutSec 10
    if (!$statistics.Content.Contains('运行观测报告') -or $statistics.Content.Contains($queued.id)) {
        throw 'Export must contain the report without task identifiers'
    }
    Write-Output 'OK: live aggregate and de-identified report'
    $seedPath = "/api/tasks/$($seed.id)"
    $rejected = Post-Json "$seedPath/review" @{decision='reject';comment='Review changes separately'} $reviewer
    $afterRejection = Get-Json "$seedPath/dependencies" $reviewer
    if ($afterRejection.task_id -ne $seed.id -or
        $afterRejection.candidate_revision -cne $proposal.candidate_revision -or
        (Get-Json "$seedPath/snapshot").repo) {
        throw 'Rejected demo must remain inspectable without creating a snapshot'
    }
    $attempt = Invoke-WebRequest "$url$seedPath/revise" -Method Post -ContentType 'application/json' -Headers @{
        'Idempotency-Key'=[guid]::NewGuid().ToString('N')
    } -Body (@{
        mode='remote';prompt='Rework the rejected sample';repo_id=$seed.repo_id
        rejection_digest=('0' * 64);confirm_remote=$true;context_digest=('0' * 64)
    } | ConvertTo-Json -Compress) -SkipHttpErrorCheck -TimeoutSec 10
    if ($rejected.status -ne 'rejected' -or $rejected.rejection_digest -or
        $attempt.StatusCode -ne 409 -or (Get-Json '/api/tasks').Count -ne 3) {
        throw 'Demo rejection must not be used to create a remote revision'
    }
    if ((Get-Json '/api/inbox').items.Count -or (Get-Json '/api/inbox' $reviewer).items.Count) {
        throw 'Terminal tasks unexpectedly actionable'
    }
    Write-Output 'OK: keyset inbox -> author -> reviewer -> both empty'
    Write-Output 'OK: rejected demo cannot launch a remote revision, no extra jobs'
    $bundle = Invoke-WebRequest "$url$path/handoff" -TimeoutSec 10
    if ($bundle.RawContentLength -lt 1200) { throw 'No bundle' }
    $dir = [IO.Directory]::CreateDirectory((Join-Path $pwd '.local'))
    $artifact = Join-Path $dir.FullName ($project + '.zip')
    $python = if (Test-Path .venv/Scripts/python.exe) { '.venv/Scripts/python.exe' } else { 'python' }
    try {
        [IO.File]::WriteAllBytes($artifact, $bundle.Content)
        $json = & $python -I -S scripts/verify_handoff.py $artifact --json --expect-task $queued.id --expect-base $confirm.base_revision --expect-patch $confirm.patch_sha256 --expect-result $created.repo.revision
        if ($LASTEXITCODE) { throw "Offline verification failed: $json" }
        $audit = $json | ConvertFrom-Json
        if (!$audit.ok -or $audit.resolved_threads -ne 1 -or $audit.changed_files -ne 2) {
            throw 'Unexpected offline verification report'
        }
        Write-Output 'OK: offline review ZIP, one resolved anchor and exact derived revision'
    } finally {
        if (Test-Path -LiteralPath $artifact) { Remove-Item -LiteralPath $artifact }
    }
    Write-Output 'OK: PostgreSQL -> worker -> two impact scopes -> comparison -> independent review -> handoff'

    # Docker can mark a paused service unhealthy until the next successful probe.
    for ($i=0; $i -lt 20; $i++) {
        $state = @(dc ps --format '{{.Service}}:{{.Health}}' | Sort-Object)
        if (($state -join ',') -eq 'api:healthy,db:healthy,worker:healthy') { break }
        Start-Sleep -Seconds 1
    }
    if (($state -join ',') -ne 'api:healthy,db:healthy,worker:healthy') { throw "Unhealthy stack: $state" }
    Write-Output "OK: $state"
} finally {
    try {
        if ($project -match '^repomind-smoke-[0-9a-f]{32}$') { dc down --volumes --timeout 5 }
    } finally {
        Pop-Location
        foreach ($name in $previous.Keys) {
            [Environment]::SetEnvironmentVariable($name, $previous[$name])
        }
    }
}
