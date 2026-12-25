"""No access to grading tests, reference fixes or target metadata in the probe adapter."""

from repomind import execution_trials


def isolated(
    case,
    trace,
    *,
    challenge=None,
    contract=None,
    judge=None,
    policy=None,
    critic=None,
    critic_budget=None,
):
    import oss50_box as box
    from oss100_probe_box import make_runner

    # The environment contains the approved original source and fixed dependencies only.
    env = {k: case[k] for k in ("id", "sha256", "group", "wheels", "bootstrap")}
    run = make_runner(env, observe=True) if challenge is not None else make_runner(env)

    review = make_runner(env) if critic is not None else None

    def evaluate(files, diff, probes):
        # Bind each patch to a fresh original, including comment-mask restoration.
        overlay = box.full_overlay(dict(env, test_files={}), files, diff) if diff else {}
        if review is not None and len(probes) == 4:
            return review(overlay, probes)
        return run(overlay, probes)

    return execution_trials.bind(
        evaluate,
        trace,
        challenge=challenge,
        contract=contract,
        judge=judge,
        policy=policy,
        critic=critic,
        critic_budget=critic_budget,
    )
