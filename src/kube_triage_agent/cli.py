"""Command line interface for kube-triage-agent."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

import typer
import uvicorn
from pydantic import ValidationError

from kube_triage_agent import __version__
from kube_triage_agent.agent import (
    AgentConfig,
    AlertParseError,
    TriageAgent,
    format_report_text,
    manual_alert,
)
from kube_triage_agent.agent.alert import manual_target
from kube_triage_agent.config import Settings
from kube_triage_agent.evaluation import (
    DEFAULT_PRICES_FILE,
    DEFAULT_SCENARIOS_DIR,
    DEFAULT_WAIT_TIMEOUT_SECONDS,
    RUNS_FILE,
    SUMMARY_FILE,
    ClusterError,
    Evaluator,
    JsonLinesWriter,
    Kubectl,
    ModelUnderTest,
    Prices,
    PricesError,
    RunRecord,
    ScenarioError,
    failure_signal,
    format_markdown,
    format_text,
    kube_context,
    load_prices,
    load_scenarios,
)
from kube_triage_agent.evidence import gather_pod_evidence
from kube_triage_agent.k8s import K8sClients, KubeConfigError, load_clients
from kube_triage_agent.k8s.pods import DEFAULT_TAIL_LINES, MAX_TAIL_LINES
from kube_triage_agent.llm import LLM, LLMConfigError, LLMProviderName, LLMSettings, create_llm
from kube_triage_agent.llm.settings import default_timeout_seconds
from kube_triage_agent.logs import configure_json_logging
from kube_triage_agent.notify import NotifierConfigError, NotifierSettings, create_notifiers
from kube_triage_agent.prometheus import PrometheusClient
from kube_triage_agent.server import InvestigationService, ServerSettings, create_app
from kube_triage_agent.tool_output import render_tool_output

app = typer.Typer(
    name="kube-triage",
    help="Investigate Prometheus Alertmanager alerts with read-only Kubernetes tools.",
    no_args_is_help=True,
    add_completion=False,
)

NamespaceOption = Annotated[str, typer.Option("--namespace", "-n", help="Namespace of the pod.")]
PodOption = Annotated[str, typer.Option("--pod", "-p", help="Name of the pod.")]
ContextOption = Annotated[
    str | None,
    typer.Option(help="Kubeconfig context. Overrides KUBE_TRIAGE_KUBE_CONTEXT."),
]
PrometheusOption = Annotated[
    str | None,
    typer.Option(help="Prometheus base URL. Overrides KUBE_TRIAGE_PROMETHEUS_URL."),
]
# Results of kube-triage eval go to a new directory in here, which git ignores.
DEFAULT_EVAL_OUTPUT = Path("eval-results")


def _print_version() -> None:
    typer.echo(f"kube-triage {__version__}")


def _version_callback(value: bool) -> None:
    if value:
        _print_version()
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Print the version and exit.",
        ),
    ] = False,
) -> None:
    """Investigate Prometheus Alertmanager alerts with read-only Kubernetes tools."""


@app.command("version")
def version_command() -> None:
    """Print the version."""
    _print_version()


def _settings(context: str | None, prometheus_url: str | None) -> Settings:
    overrides: dict[str, Any] = {"kube_context": context, "prometheus_url": prometheus_url}
    try:
        return Settings(**{key: value for key, value in overrides.items() if value})
    except ValidationError as error:
        typer.echo(f"Invalid configuration: {error}", err=True)
        raise typer.Exit(code=2) from error


def _clients(settings: Settings) -> K8sClients:
    try:
        return load_clients(settings)
    except KubeConfigError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error


def _prometheus(settings: Settings) -> PrometheusClient | None:
    if not settings.prometheus_url:
        return None
    return PrometheusClient(settings.prometheus_url, timeout=settings.prometheus_timeout_seconds)


def _llm() -> tuple[LLMSettings, LLM]:
    try:
        llm_settings = LLMSettings()
        return llm_settings, create_llm(llm_settings)
    except (ValidationError, LLMConfigError) as error:
        typer.echo(f"Invalid LLM configuration: {error}", err=True)
        raise typer.Exit(code=2) from error


def _agent(
    settings: Settings,
    llm_settings: LLMSettings,
    llm: LLM,
    clients: K8sClients,
    prometheus: PrometheusClient | None,
) -> TriageAgent:
    return TriageAgent(
        llm,
        clients,
        prometheus=prometheus,
        config=AgentConfig(
            max_iterations=settings.agent_max_iterations,
            time_budget_seconds=settings.agent_timeout_seconds
            or default_timeout_seconds(llm_settings.provider),
            llm_timeout_seconds=llm_settings.request_timeout_seconds(),
            max_tool_output_chars=settings.max_tool_output_chars,
            max_transcript_chars=llm_settings.max_conversation_chars(),
        ),
    )


@app.command()
def inspect(
    namespace: NamespaceOption,
    pod: PodOption,
    container: Annotated[
        str | None,
        typer.Option("--container", "-c", help="Only fetch logs of this container."),
    ] = None,
    tail_lines: Annotated[
        int,
        typer.Option(min=1, max=MAX_TAIL_LINES, help="Number of log lines to fetch."),
    ] = DEFAULT_TAIL_LINES,
    since_minutes: Annotated[
        int,
        typer.Option(min=1, help="Time window for namespace events, in minutes."),
    ] = 30,
    context: ContextOption = None,
    prometheus_url: PrometheusOption = None,
) -> None:
    """Print the evidence the agent gathers about a pod, redacted and truncated."""
    settings = _settings(context, prometheus_url)
    clients = _clients(settings)
    prometheus = _prometheus(settings)
    try:
        items = gather_pod_evidence(
            clients,
            namespace,
            pod,
            container=container,
            tail_lines=tail_lines,
            events_window=timedelta(minutes=since_minutes),
            prometheus=prometheus,
            max_chars=settings.max_tool_output_chars,
        )
    finally:
        if prometheus is not None:
            prometheus.close()

    for item in items:
        typer.echo(f"== {item.title} ==")
        typer.echo(
            render_tool_output(item.result, max_chars=settings.max_tool_output_chars, indent=2)
        )
        typer.echo("")


def _parse_labels(values: list[str] | None) -> dict[str, str]:
    """Parse KEY=VALUE options into alert labels."""
    labels: dict[str, str] = {}
    for value in values or []:
        key, separator, label = value.partition("=")
        if not (separator and key.strip() and label.strip()):
            typer.echo(
                f"Invalid label {value!r}. Use KEY=VALUE, such as job_name=backup.", err=True
            )
            raise typer.Exit(code=2)
        labels[key.strip()] = label.strip()
    return labels


@app.command()
def investigate(
    namespace: Annotated[
        str | None,
        typer.Option("--namespace", "-n", help="Namespace of the pod or of the labeled object."),
    ] = None,
    pod: Annotated[str | None, typer.Option("--pod", "-p", help="Name of the pod.")] = None,
    label: Annotated[
        list[str] | None,
        typer.Option(
            "--label",
            "-l",
            help="An alert label as KEY=VALUE that names another object to investigate "
            "instead of a pod, such as job_name=backup, persistentvolumeclaim=data, "
            "service=web, or node=worker-1. Repeat it for several labels.",
        ),
    ] = None,
    container: Annotated[
        str | None,
        typer.Option("--container", "-c", help="Container to focus on."),
    ] = None,
    alert_name: Annotated[
        str,
        typer.Option(
            help="Alert name that selects the evidence to gather, such as ContainerOOMKilled."
        ),
    ] = "ManualInvestigation",
    context: ContextOption = None,
    prometheus_url: PrometheusOption = None,
    output_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Log the progress of the agent.")
    ] = False,
) -> None:
    """Run the triage agent on a pod, or on the object that labels name, and print its report."""
    labels = _parse_labels(label)
    try:
        alert = manual_alert(
            namespace, pod, container=container, alert_name=alert_name, labels=labels
        )
    except AlertParseError as error:
        typer.echo(f"Invalid alert: {error}", err=True)
        raise typer.Exit(code=2) from error
    if verbose:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = _settings(context, prometheus_url)
    llm_settings, llm = _llm()
    prometheus = _prometheus(settings)
    agent = _agent(settings, llm_settings, llm, _clients(settings), prometheus)
    target = manual_target(namespace, pod, labels)
    typer.echo(f"Investigating {target} with {llm.description}.", err=True)
    try:
        report = agent.run(alert)
    finally:
        if prometheus is not None:
            prometheus.close()
    typer.echo(report.model_dump_json(indent=2) if output_json else format_report_text(report))


def _eval_llms(specs: list[str] | None) -> list[tuple[LLMSettings, LLM]]:
    """Build the model of each provider:model option, or the configured model without one."""
    llms: dict[str, tuple[LLMSettings, LLM]] = {}
    options: list[str | None] = list(specs) if specs else [None]
    for spec in options:
        try:
            if spec is None:
                llm_settings = LLMSettings()
            else:
                provider, _, model = spec.partition(":")
                # An explicit None keeps LLM_MODEL from naming the model of another provider.
                llm_settings = LLMSettings(provider=provider.strip(), model=model.strip() or None)
            llm = create_llm(llm_settings)
        except (ValidationError, LLMConfigError) as error:
            shown = f"--model {spec}" if spec else "LLM configuration"
            typer.echo(
                f"Invalid {shown}: {error}\nUse provider:model, such as fake:fake or "
                "ollama:qwen3:8b, with a provider of "
                f"{', '.join(provider.value for provider in LLMProviderName)}.",
                err=True,
            )
            raise typer.Exit(code=2) from error
        llms.setdefault(f"{llm.provider.value}:{llm.model_name}", (llm_settings, llm))
    return list(llms.values())


def _eval_prices(path: Path | None) -> Prices | None:
    """Load the prices file. The default file is optional, a named file is required."""
    if path is None and not DEFAULT_PRICES_FILE.is_file():
        return None
    try:
        return load_prices(path or DEFAULT_PRICES_FILE)
    except PricesError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=2) from error


def _eval_output(output: Path | None, started_at: datetime) -> Path:
    """Create the results directory, and refuse one that already holds results."""
    directory = output or DEFAULT_EVAL_OUTPUT / started_at.strftime("%Y%m%dT%H%M%SZ")
    if (directory / RUNS_FILE).exists():
        typer.echo(
            f"{directory} already holds the results of an evaluation. Choose another --output.",
            err=True,
        )
        raise typer.Exit(code=2)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@app.command("eval")
def eval_command(
    scenario: Annotated[
        list[str] | None,
        typer.Option(
            "--scenario",
            "-s",
            help="A scenario to evaluate, such as crashloop or backend-partition. Repeat it "
            "for several scenarios. Default: every scenario. The chaos scenarios need Chaos "
            "Mesh, which make chaos-install installs.",
        ),
    ] = None,
    model: Annotated[
        list[str] | None,
        typer.Option(
            "--model",
            "-m",
            help="A model to evaluate as provider:model, such as ollama:qwen3:8b, or a provider "
            "alone for its default model. Repeat it to compare models. Default: the model of "
            "LLM_PROVIDER and LLM_MODEL.",
        ),
    ] = None,
    runs: Annotated[
        int,
        typer.Option(
            min=1, help="Investigations of each scenario with each model, to measure consistency."
        ),
    ] = 1,
    output: Annotated[
        Path | None,
        typer.Option(
            help="Directory for runs.jsonl and summary.md. Default: a new directory in "
            f"{DEFAULT_EVAL_OUTPUT}/ named after the start time."
        ),
    ] = None,
    prices: Annotated[
        Path | None,
        typer.Option(
            help="YAML file with the price per million input and output tokens of each model. "
            f"Default: {DEFAULT_PRICES_FILE} when it exists. Without prices, only tokens are "
            "reported."
        ),
    ] = None,
    scenarios_dir: Annotated[
        Path, typer.Option(help="Directory that holds the scenario folders.")
    ] = DEFAULT_SCENARIOS_DIR,
    wait_timeout: Annotated[
        float,
        typer.Option(
            min=1,
            help="Seconds to wait until the failure of a scenario is visible, and until the "
            "demo app of a chaos scenario is healthy.",
        ),
    ] = DEFAULT_WAIT_TIMEOUT_SECONDS,
    context: ContextOption = None,
    prometheus_url: PrometheusOption = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Log the progress of the agent.")
    ] = False,
) -> None:
    """Measure how well each model diagnoses the failure scenarios.

    Each scenario is applied with kubectl in a namespace of its own, eval-<scenario>, and
    deleted again afterwards. A chaos scenario deploys a healthy demo app there, applies a
    Chaos Mesh experiment once the app is healthy, and removes the experiment before the
    namespace. The investigations themselves use the read-only tools of the agent, as
    kube-triage investigate does.
    """
    try:
        selected = load_scenarios(scenarios_dir, scenario or [])
        signals = [failure_signal(item) for item in selected]
    except ScenarioError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=2) from error
    settings = _settings(context, prometheus_url)
    llms = _eval_llms(model)
    price_list = _eval_prices(prices)
    try:
        cluster_context = kube_context(settings.kube_context)
    except ClusterError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    settings = settings.model_copy(update={"kube_context": cluster_context})
    clients = _clients(settings)
    started_at = datetime.now(UTC)
    directory = _eval_output(output, started_at)
    if verbose:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    prometheus = _prometheus(settings)
    models = [
        ModelUnderTest(
            name=f"{llm.provider.value}:{llm.model_name}",
            investigate=_agent(settings, llm_settings, llm, clients, prometheus).run,
        )
        for llm_settings, llm in llms
    ]
    writer = JsonLinesWriter(directory / RUNS_FILE)

    def record(run_record: RunRecord) -> None:
        writer.write(run_record)
        typer.echo(run_record.describe(), err=True)

    typer.echo(
        f"Evaluating {len(selected)} scenarios with {', '.join(m.name for m in models)}, "
        f"{runs} runs each, on the context {cluster_context}. Results go to {directory}.",
        err=True,
    )
    for item, signal in zip(selected, signals, strict=True):
        experiment = (
            f"applies {item.describe_experiment()} to the healthy demo app, then "
            if item.chaos
            else ""
        )
        typer.echo(f"  {item.name}: {experiment}waits until {signal}.", err=True)
    evaluator = Evaluator(
        cluster=Kubectl(cluster_context),
        clients=clients,
        on_record=record,
        log=lambda message: typer.echo(message, err=True),
        wait_timeout=wait_timeout,
        prices=price_list,
    )
    try:
        result = evaluator.run(selected, models, runs)
    finally:
        if prometheus is not None:
            prometheus.close()

    currency = price_list.currency if price_list is not None else None
    markdown = format_markdown(result.records, started_at=started_at, runs=runs, currency=currency)
    (directory / SUMMARY_FILE).write_text(markdown, encoding="utf-8")
    typer.echo("")
    typer.echo(format_text(result.records, currency))
    typer.echo(f"Wrote {directory / RUNS_FILE} and {directory / SUMMARY_FILE}.", err=True)
    if not result.succeeded:
        problems = [*result.cleanup_failures]
        errors = sum(record.status == "error" for record in result.records)
        if errors:
            problems.insert(0, f"Runs that could not be scored: {errors}.")
        typer.echo("The evaluation had errors. " + " ".join(problems), err=True)
        raise typer.Exit(code=1)


@app.command()
def serve() -> None:
    """Run the Alertmanager webhook server and notify about each investigation.

    The server listens on KUBE_TRIAGE_SERVER_HOST and KUBE_TRIAGE_SERVER_PORT and logs
    JSON lines to stderr. The console notifier prints reports to stdout.
    """
    settings = _settings(None, None)
    try:
        server_settings = ServerSettings()
        notifiers = create_notifiers(NotifierSettings())
    except (ValidationError, NotifierConfigError) as error:
        typer.echo(f"Invalid server configuration: {error}", err=True)
        raise typer.Exit(code=2) from error
    llm_settings, llm = _llm()
    clients = _clients(settings)
    prometheus = _prometheus(settings)
    agent = _agent(settings, llm_settings, llm, clients, prometheus)
    service = InvestigationService(
        agent.run,
        notifiers,
        cooldown_seconds=settings.dedup_cooldown_minutes * 60,
        concurrency=settings.max_concurrent_investigations,
    )
    token = server_settings.webhook_token
    application = create_app(service, webhook_token=token.get_secret_value() if token else None)

    configure_json_logging()
    logging.getLogger(__name__).info(
        "Starting the webhook server",
        extra={
            "host": settings.server_host,
            "port": settings.server_port,
            "llm": llm.description,
            "bearer_auth": "enabled" if token else "disabled",
        },
    )
    try:
        uvicorn.run(
            application, host=settings.server_host, port=settings.server_port, log_config=None
        )
    finally:
        if prometheus is not None:
            prometheus.close()
