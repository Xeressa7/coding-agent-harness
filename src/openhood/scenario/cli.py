"""Developer CLI for the scenario laboratory: `openhood scenario list|run`."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from openhood.scenario.evaluate import (
    build_report,
    format_list_markdown,
    format_markdown,
    format_tradeoff_markdown,
    tradeoff_report,
)
from openhood.scenario.probe import (
    ProbeError,
    format_probe_table,
    run_probes,
)
from openhood.scenario.schema import list_scenarios, load_providers

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Senaryo laboratuvarı: sahte sağlayıcı/plan arkları (lab referansı, canlı LLM değil).",
)


def _list_payload() -> list[dict[str, Any]]:
    profiles = load_providers()
    rows: list[dict[str, Any]] = []
    for name in list_scenarios():
        from openhood.scenario.schema import load_scenario

        scenario = load_scenario(name)
        rows.append(
            {
                "name": name,
                "description": scenario.description,
                "provider_count": len(scenario.providers),
                "providers": [
                    {
                        "id": provider_id,
                        "plan": profiles[provider_id].plan,
                        "label": profiles[provider_id].label,
                        "kind": profiles[provider_id].kind,
                        "usage": profiles[provider_id].usage,
                        "uncertain": profiles[provider_id].uncertain,
                    }
                    for provider_id in scenario.providers
                ],
                "held": list(scenario.held),
                "tags": list(scenario.tags),
            }
        )
    return rows


@app.command("list")
def list_command(
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """Liste: senaryo adları, sağlayıcı sayısı, plan etiketleri."""
    payload = _list_payload()
    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    for row in payload:
        plans = ", ".join(
            f"{provider['id']} ({provider['plan']}/{provider['kind']})"
            for provider in row["providers"]
        )
        typer.echo(f"{row['name']} [{row['provider_count']}] {plans}")
        typer.echo(f"  {row['description']}")


@app.command("run")
def run_command(
    name: Annotated[str | None, typer.Argument(help="Senaryo adı; boşsa tümü")] = None,
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """Bir senaryoyu (ya da tümünü) deterministik lab referansıyla koştur ve raporla."""
    names = [name] if name else list_scenarios()
    if name and name not in list_scenarios():
        typer.echo(f"bilinmeyen senaryo: {name}", err=True)
        raise typer.Exit(2)
    if len(names) == 1:
        report = build_report(names[0])
        if json_output:
            typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            typer.echo(format_markdown(report))
        return
    reports = [build_report(item) for item in names]
    if json_output:
        typer.echo(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        typer.echo(format_list_markdown(reports))


@app.command("tradeoff")
def tradeoff_command(
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """PR-2 lab-only worker-fit guardrail ve objective trade-off raporu (açık opt-in)."""
    report = tradeoff_report()
    if json_output:
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        typer.echo(format_tradeoff_markdown(report))


# --- PR-3 lab-only synthetic evaluation commands (explicit opt-in; defaults unchanged) ---

synthetic_app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="PR-3 sentetik değerlendirme laboratuvarı (lab-only; production değil).",
)


@synthetic_app.command("run")
def synthetic_run_command(
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """Frozen 32 senaryo × 12 profili lab-only değerlendir."""
    from openhood.scenario.synthetic.manifest import load_suite
    from openhood.scenario.synthetic.runner import evaluate_suite, evaluation_artifact

    evaluation = evaluate_suite(load_suite())
    payload = evaluation_artifact(evaluation)
    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    typer.echo(
        f"synthetic scenarios={payload['scenario_count']} profiles={payload['profile_count']} "
        f"evaluations={payload['evaluation_count']} missing={payload['missing_evaluation_count']} "
        f"errors={payload['error_count']} result_fingerprint={payload['result_fingerprint']}"
    )
    typer.echo(f"manifest_sha256={payload['manifest_sha256']}")


@synthetic_app.command("report")
def synthetic_report_command(
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """PR-3 sentetik rapor (13 bölüm Markdown veya JSON artifact)."""
    from openhood.scenario.synthetic.report import (
        format_synthetic_markdown,
        synthetic_report,
    )

    report = synthetic_report()
    if json_output:
        typer.echo(json.dumps(report, ensure_ascii=False, indent=2))
        return
    typer.echo(format_synthetic_markdown(report))


@synthetic_app.command("manifest")
def synthetic_manifest_command(
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """Frozen sentetik manifest bilgisi."""
    from openhood.scenario.synthetic.manifest import load_suite, manifest_hash
    from openhood.scenario.synthetic.report import manifest_artifact

    suite = load_suite()
    artifact = manifest_artifact(suite)
    if json_output:
        typer.echo(json.dumps(artifact, ensure_ascii=False, indent=2))
        return
    typer.echo(
        f"suite={suite.suite_id} scenarios={len(suite.records)} "
        f"manifest_sha256={manifest_hash(suite)} protocol_commit={suite.protocol_commit}"
    )


app.add_typer(synthetic_app, name="synthetic")


@app.command("probe")
def probe_command(
    names: Annotated[list[str] | None, typer.Argument(help="Senaryo adları; boşsa tümü")] = None,
    llm: Annotated[
        str,
        typer.Option("--llm", help="Gerçek model: provider/model"),
    ] = ...,  # pyright: ignore[reportArgumentType]
    effort: Annotated[
        str | None, typer.Option("--effort", help="Effort seviyesi (sağlayıcının listesinden)")
    ] = None,
    runs: Annotated[int, typer.Option("--runs", help="Senaryo başına tekrar sayısı")] = 1,
    max_usd: Annotated[
        float | None,
        typer.Option(
            "--max-usd", help="Sert harcama tavanı (USD); zorunlu, 0 ağ çağrısını reddeder"
        ),
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="JSON çıktı dosyası; verilmezse dosyaya yazılmaz"),
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", help="JSON çıktısı")] = False,
) -> None:
    """Gerçek LLM probe'u: üretim prompt/listesiyle gerçek sağlayıcı adaptörünü sorar."""
    if max_usd is None or max_usd <= 0:
        typer.echo(
            "--max-usd pozitif bir sayı olmalı; açık bütçe olmadan gerçek LLM çağrısı yapılmaz "
            "(0 = ağ reddi).",
            err=True,
        )
        raise typer.Exit(2)
    scenario_names = names or list_scenarios()
    try:
        payload = asyncio.run(
            run_probes(
                scenario_names,
                llm_spec=llm,
                effort=effort,
                runs=runs,
                max_usd=max_usd,
                out=out,
            )
        )
    except ProbeError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        typer.echo(format_probe_table(payload))
    if payload.get("stop_message"):
        typer.echo(payload["stop_message"], err=True)
