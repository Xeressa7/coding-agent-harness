// Shapes of what the sidecar returns (cli/desktop/service.py builds them).

export interface DiffRow {
  kind: "add" | "del" | "ctx" | "gap";
  number: number;
  text: string;
}

export interface Git {
  branch: string;
  detached: boolean;
  changed: string[];
  line: string;
}

export interface ToolRow {
  verb: string;
  target: string;
  status: "running" | "done" | "failed";
  /** It did not work out: the call failed or its command ended with an error code. */
  bad: boolean;
  outcome: string;
  seconds: number | null;
  added: number | null;
  removed: number | null;
  /** The row's number when it has something to show: opening it asks for `OpenedRow`. */
  opens: number | null;
}

/** An opened tool row: a diff or a text, and what needs saying about it. */
export interface OpenedRow {
  rows: DiffRow[];
  text: string;
  notes: string[];
}

/** The agent's work plan as one call wrote it. */
export interface Plan {
  text: string;
  steps: { step: string; status: string }[];
}

export interface Message {
  kind: "user" | "agent" | "note" | "error" | "question" | "tool" | "part";
  text: string;
  tool?: ToolRow;
  /** A tool row that wrote the plan. */
  plan?: Plan;
  /** A note a harness layer left in the conversation: which layer. */
  layer?: string;
  /** A part that started or ended: whose, and which of the two. */
  role?: PartRole;
  phase?: "started" | "done" | "failed" | "stopped";
  /** The same intervention's number in the harness list. */
  n?: number;
  /** The step of the last task it came from. */
  step?: number;
}

export interface Intervention {
  /** Running number in the session: a stable key. */
  n: number;
  step: number;
  layer: string;
  title: string;
  summary: string;
  /** The event's own word for what the layer did, when it has one. */
  does: string;
  /** What the events carry about it (a summary: context before and after, who wrote it). */
  facts: { label: string; value: string }[];
}

/** One notch of the step strip; step 0 is the task's start. `marks` are intervention numbers. */
export interface StepMark {
  n: number;
  marks: number[];
  label: string;
  /** How long the model took, and the tokens in the window after its reply. */
  seconds: number | null;
  context: number | null;
  tools: { verb: string; bad: boolean }[];
}

export interface Session {
  id: string;
  title: string;
  state: "idle" | "running" | "waiting";
  running: boolean;
  /** Tasks started so far. */
  task: number;
  /** Written while a task ran, not read by the agent yet. */
  queued: string[];
  /** The task runs, or a background part of it still does. */
  working: boolean;
  status: string;
  project: string;
  path: string;
  label: string;
  messages: Message[];
  interventions: Intervention[];
  strip: StepMark[];
  models: { name: string; calls: number; cost: string }[];
  checkpoints: number;
  /** Latest task's total steps: leader plus every crew part. */
  steps: number;
  stepsTitle: string;
  duration: string;
  leader: { steps: number; tokens: string; cost: string };
  crew: { parts: number; steps: number; tokens: string; cost: string };
  /** Some leader or crew usage had no token/cost report; the totals are lower bounds. */
  tokensPartial: boolean;
  costPartial: boolean;
  stages: { key: string; label: string; status: "running" | "done" | "failed"; count: number; target: string }[];
  flow: FlowItem[];
  plan: string[];
  memory: string[];
  touched: { path: string; marks: string }[];
  tokens: string;
  cost: string;
  permission: { id: number; title: string; name: string; summary: string; diff: DiffRow[] | null } | null;
  question: { question: string; options: string[]; why: string } | null;
  changes: number;
  warning: string;
  git: Git | null;
  logPath: string;
  /** Both crew layers are open: a task here is split into parts. */
  crewOn: boolean;
}

export interface SidebarRow {
  key: string;
  id: string | null;
  title: string;
  tip: string;
  state: "idle" | "running" | "waiting" | "";
  project: string;
  changed: number;
  pinned: boolean;
}

export interface Sidebar {
  groups: { key: string; label: string; rows: SidebarRow[] }[];
  searching: boolean;
}

/** A task of the working folder. `harness` and `failed` are step numbers; 0 is the task's start. */
export interface TaskRow {
  /** The open session; null for a task read from a saved one. */
  id: string | null;
  key: string;
  state: "run" | "ask" | "review" | "done" | "stopped" | "problem";
  text: string;
  sub: string;
  steps: number;
  harness: number[];
  failed: number[];
  /** The step line in words. */
  line: string;
  time: string;
  cost: string;
}

export interface Home {
  model: string;
  permission: string;
  layers: string;
  project: { name: string; path: string; shown: string; git: Git | null };
}

export interface Tasks {
  open: TaskRow[];
  done: TaskRow[];
}

export interface ProjectRow {
  path: string;
  shown: string;
  name: string;
  exists: boolean;
  active: boolean;
  inUse: boolean;
  meta: string;
}

export interface Review {
  busy: boolean;
  message: string;
  items: {
    path: string;
    /** Content id: another one means the file changed since. */
    version: string;
    kept: boolean;
    status: string;
    code: string;
    note: string;
    added: number;
    removed: number;
    revertable: boolean;
    rejectText: string;
    /** How many changed places can be decided one by one; 0: only the whole file. */
    hunks: number;
    keptHunks: string[];
    rejectHunkText: string;
  }[];
  decided: string;
  rejectRestText: string;
  /** How the last task's commands ended; "" when it ran none. */
  commands: string;
  /** What the harness did in the last task. */
  harness: { text: string; layers: { layer: string; title: string; count: number; effect: string }[] } | null;
  history: { text: string; verdict: string }[];
  repo: Git | null;
}

export interface Terminal {
  reason: string;
  canRun: boolean;
  commands: { id: string; command: string; running: boolean; failed: boolean; output: string; outcome: string }[];
  jobs: { id: string; command: string; running: boolean; state: string; output: string }[];
  nextId: string;
  yours: { id: string; command: string; running: boolean; failed: boolean; output: string; background: boolean; state: string }[];
}

export interface LayerRow {
  name: string;
  title: string;
  detail: string;
  long: string;
  /** "prompt": switching it resets the provider's cache. */
  effect: string;
  on: boolean;
  /** How often it stepped in lately, "" when it never did. */
  seen: string;
  /** The experiment that measures it, "" when ordinary tasks cannot. */
  command: string;
}

type RunLine = Pick<TaskRow, "steps" | "harness" | "failed" | "line"> & { outcome: string };

/** A layer's newest experiment: closed against open. */
export interface Measured {
  off: { rate: number; low: number; high: number };
  on: { rate: number; low: number; high: number };
  line: string;
  verdict: string;
  why: string;
  rows: [string, string, string][];
  task: string;
  pair: { off: RunLine; on: RunLine };
}

export interface Layers {
  busy: boolean;
  pack: string;
  packs: { name: string; note: string; on: string[] }[];
  default: { pack: string; on: string[] };
  now: string;
  groups: { key: string; label: string; note: string; rows: LayerRow[] }[];
  measured: Record<string, Measured>;
  /** The design guide's stages: code, name, who runs it, what happens. */
  stages: [string, string, string, string][];
}

export interface Settings {
  busy: boolean;
  model: string;
  models: { value: string; label: string; current: boolean }[];
  modelsNote: string;
  efforts: { value: string; label: string; current: boolean }[];
  effortsNote: string;
  connections: { name: string; label: string; ready: boolean }[];
  themes: { value: string; label: string; current: boolean }[];
}

export interface FlowItem {
  kind: "step" | "note";
  key: string;
  detail: string;
  outcome: string;
  seconds: number | null;
  status: "running" | "done" | "failed";
}

export interface ConnectionItem {
  name: string;
  label: string;
  title: string;
  blurb: string;
  kind: "login" | "key" | "local";
  ready: boolean;
  source: string;
}

export interface Connections {
  items: ConnectionItem[];
  login: { state: "idle" | "waiting"; message: string; url: string };
}

export interface Outcome {
  ok: boolean;
  text: string;
}

export interface ContextGauge {
  used: number;
  window: number | null;
  percent: number | null;
  short: string; // "47 / 200 bin"
  sentence?: string;
  tone: "" | "ok" | "warn" | "err";
}

export interface Meter {
  context: ContextGauge | null;
  /** Where on the window an open layer steps in by itself, in percent. */
  marks: { layer: string; label: string; percent: number }[];
  tokens: number | null;
  cost: string;
  tokensPartial: boolean;
  costPartial: boolean;
  leader: { steps: number; tokens: number | null; cost: string };
  crew: { parts: number; steps: number; tokens: number | null; cost: string };
  limits: { label: string; percent: number | null; detail: string; resets: string; tone: "" | "ok" | "warn" | "err" }[];
}

export interface StepSeries {
  basis: "cost" | "tokens" | null;
  points: { n: number; value: number; text: string }[];
  peak: { n: number; text: string; label: string } | null;
}

export interface Inside {
  sections: { kind: string; label: string; name: string; source: string; tokens: number }[];
  tools: { name: string; description: string; tokens: number }[];
  layers: { name: string; title: string; detail: string; on: boolean; group: string }[];
  fixed: number;
  context: ContextGauge | null;
  estimated: boolean;
  steps: StepSeries;
  busy: boolean;
  model: string;
}

export interface CompareArm {
  key: string;
  label: string;
  state: string;
  problem: string;
  steps: number;
  toolCalls: number;
  toolErrors: number;
  tokens: number | null;
  cost: number | null;
  seconds: number;
  answer: string;
  files: { path: string; code: string; status: string }[];
  check: { ok: boolean; output: string } | null;
}

export interface Compare {
  id: string;
  task: string;
  check: string;
  running: boolean;
  sameSetup: boolean | null;
  layerDiff: { onlyA: string[]; onlyB: string[] };
  arms: [CompareArm, CompareArm];
}

export interface TimelineStep {
  index: number;
  label: string;
  time: string;
  latest: boolean;
  files: { path: string; code: string; status: string }[];
  restoreText: string;
}

export interface Timeline {
  available: boolean;
  busy: boolean;
  note?: string;
  steps: TimelineStep[];
}

export type CrewRole = "main" | "worker" | "researcher" | "designer" | "reviewer";
/** A crew role, or another harness a part was handed to (no crew picture). */
export type PartRole = CrewRole | "claude";
export type PartState = "waiting" | "running" | "done" | "failed" | "stopped";
export type LeaderState = "idle" | "working" | "waiting" | "done" | "failed" | "stopped";

export interface CrewStep {
  verb: string;
  label: string;
  target: string;
  bad: boolean;
}

export interface CrewPart {
  id: string | null;
  call_id: string;
  role: PartRole;
  role_label: string;
  title: string;
  state: PartState;
  state_label: string;
  model: string | null;
  provider_label: string;
  effort: string | null;
  carried: boolean;
  /** What the leader asked for, and the whole answer when it waited for it. */
  asked: string;
  answer: string;
  /** What it did, in order. `cut` and `note` say what is missing, empty when nothing is. */
  trail: { rows: CrewStep[]; cut: string; note: string };
  background: boolean;
  started_at: string | null;
  elapsed_s: number | null;
  cost_usd: number | null;
  tokens: number | null;
  action: string;
  result: string;
  subtype: string;
  denials: string[];
}

/** The order things happened in: the leader's words before a hand-out, then the parts it sent. */
export type CrewEntry =
  | { kind: "leader"; line: string; text: string; final: boolean }
  | { kind: "round"; parts: string[] };

/** One session's leader and parts (core/crew.py, worded by cli/desktop/crew.py). */
export interface CrewView {
  leader: {
    model: string | null;
    provider_label: string;
    effort: string | null;
    state: LeaderState;
    state_label: string;
    headline: string;
    started_at: string | null;
    elapsed_s: number | null;
    cost_usd: number | null;
  };
  parts: CrewPart[];
  flow: CrewEntry[];
  /** Which task of the session this is, and all of them in the order they ran. */
  task: number;
  tasks: { index: number; label: string }[];
  totals: { parts: number; running: number; cost_usd: number | null; steps: number; tokens: number | null; elapsed_s: number | null; tally: string };
  not_split: boolean;
  /** Why the crew did not work as it was set up, one line each. */
  notes: { code: string | null; role: string | null; text: string }[];
}

export type CrewInputs = Record<"image" | "video" | "audio", boolean | null>;

export interface CrewChoice {
  provider: string;
  provider_label: string;
  model: string;
  effort: string | null;
  training: boolean;
}

export interface CrewRow extends CrewChoice {
  role: CrewRole;
  label: string;
  /** One or two sentences, written by the model that proposed the crew. */
  reason: string;
  /** Who takes the job when this model's quota runs out. */
  fallback: { provider: string; model: string; effort: string | null; reason: string } | null;
  tasks_per_month: number | null;
  unlimited: boolean;
}

/** The advise report as the Kadro page shows it (cli/desktop/crew.py `panel`). */
export interface AdvisePick {
  value: string;
  provider: string;
  provider_label: string;
  model: string;
  effort: string | null;
}

export interface AdviseAlternative {
  value: string;
  provider: string;
  provider_label: string;
  name: string;
  /** 0-100; null when this model was never measured for the role. */
  fit: number | null;
  cost: string;
  quota: string;
  quota_detail: string;
  /** What one task takes from the month's plan; empty when unknown. */
  share: string;
  context: string;
  efforts: string[];
  suitable: boolean;
  notes: string[];
}

export interface AdviseRow {
  role: CrewRole;
  now: AdvisePick | null;
  /** The role is at work: the leader always, the others while the crew is on. */
  working: boolean;
  now_spare: AdvisePick | null;
  draft: AdvisePick | null;
  draft_spare: AdvisePick | null;
  changed: boolean;
  /** Nobody is picked for the role: it runs on the shared side-job model. */
  shared: boolean;
  spare_changed: boolean;
  /** How the drafted model differs from the one at work, one phrase each. */
  deltas: string[];
  alternatives: AdviseAlternative[];
}

export interface AdvisePanel {
  /** A crew is in the settings, open or not. */
  saved: boolean;
  roles: AdviseRow[];
  draft: {
    roles: number;
    changes: number;
    main_changed: boolean;
    only_main: boolean;
    can_apply: boolean;
    /** What blocks an apply, and what is only worth knowing. */
    problems: AdviseNotice[];
    warnings: AdviseNotice[];
  };
}

export interface AdviseNotice {
  role: CrewRole | "";
  text: string;
  slot: "model" | "spare";
}

export interface AdviseReply extends Outcome {
  panel?: AdvisePanel;
}

export interface CrewSetup {
  panel: AdvisePanel;
  status: "none" | "thinking" | "proposed" | "on";
  proposed_by: { provider: string; model: string } | null;
  roles: CrewRow[];
  /** Connected providers that have plan sizes; `plan` is null until the person says which. */
  plans: { provider: string; plan: string | null; options: string[] }[];
  /** Why the last proposal failed. */
  error?: string;
}

export interface CrewCandidate {
  value: string;
  provider: string;
  provider_label: string;
  model: string;
  name: string;
  efforts: string[];
  inputs: CrewInputs;
  tasks_per_month: number | null;
  unlimited: boolean;
  training: boolean;
  current: boolean;
  suitable: boolean;
  reason: string;
}
