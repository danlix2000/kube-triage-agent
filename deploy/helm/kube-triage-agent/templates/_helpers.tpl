{{/* Name of the chart, or nameOverride. */}}
{{- define "kube-triage-agent.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Full name of the resources. A release name that contains the chart name is used as it is. */}}
{{- define "kube-triage-agent.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "kube-triage-agent.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "kube-triage-agent.selectorLabels" -}}
app.kubernetes.io/name: {{ include "kube-triage-agent.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "kube-triage-agent.labels" -}}
helm.sh/chart: {{ include "kube-triage-agent.chart" . }}
{{ include "kube-triage-agent.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "kube-triage-agent.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "kube-triage-agent.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Environment variables of the agent, built from the config and llm values. Empty values
are left out, so that the agent uses its own defaults. Integers go through int, because
Helm reads numbers as floats and would print large ones in exponent notation.
*/}}
{{- define "kube-triage-agent.env" -}}
{{- $config := .Values.config }}
{{- $llm := .Values.llm }}
{{- $env := dict
  "KUBE_TRIAGE_KUBE_CONFIG_MODE" "in_cluster"
  "KUBE_TRIAGE_SERVER_HOST" "0.0.0.0"
  "KUBE_TRIAGE_SERVER_PORT" "8080"
  "KUBE_TRIAGE_PROMETHEUS_URL" $config.prometheusUrl
  "KUBE_TRIAGE_PROMETHEUS_TIMEOUT_SECONDS" $config.prometheusTimeoutSeconds
  "KUBE_TRIAGE_K8S_TIMEOUT_SECONDS" $config.k8sTimeoutSeconds
  "KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS" (int $config.maxToolOutputChars)
  "KUBE_TRIAGE_AGENT_MAX_ITERATIONS" (int $config.agentMaxIterations)
  "KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS" $config.agentTimeoutSeconds
  "KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES" $config.dedupCooldownMinutes
  "KUBE_TRIAGE_MAX_CONCURRENT_INVESTIGATIONS" (int $config.maxConcurrentInvestigations)
  "NOTIFIERS" $config.notifiers
  "LLM_PROVIDER" $llm.provider
  "LLM_MODEL" $llm.model
  "LLM_BASE_URL" $llm.baseUrl
  "LLM_REGION" $llm.region
  "LLM_TEMPERATURE" $llm.temperature
  "LLM_THINKING" $llm.thinking
  "LLM_TIMEOUT_SECONDS" $llm.timeoutSeconds
  "LLM_MAX_TOKENS" $llm.maxTokens
  "LLM_CONTEXT_WINDOW" (int $llm.contextWindow)
}}
{{- range $name, $value := $env }}
{{- if and (not (kindIs "invalid" $value)) (ne (toString $value) "") }}
- name: {{ $name }}
  value: {{ toString $value | quote }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Label matchers of a PromQL selector, joined with commas. Empty entries are left out, so
that an empty prometheusRule.namespaceMatcher leaves a valid selector.
*/}}
{{- define "kube-triage-agent.matchers" -}}
{{- $parts := list }}
{{- range . }}
{{- if . }}
{{- $parts = append $parts . }}
{{- end }}
{{- end }}
{{- join ", " $parts }}
{{- end }}

{{/* URL of the webhook of the agent, as Alertmanager reaches it inside the cluster. */}}
{{- define "kube-triage-agent.webhookUrl" -}}
{{- printf "http://%s.%s.svc:%v/webhook/alertmanager" (include "kube-triage-agent.fullname" .) .Release.Namespace .Values.service.port }}
{{- end }}
