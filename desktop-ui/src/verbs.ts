// The icon of each kind of tool call, in the conversation and on the step strip.
import type { IconName } from "./ui";

export const VERB_ICON: Record<string, IconName> = {
  read: "read",
  search: "find",
  write: "write",
  exec: "exec",
  network: "find",
  plan: "plan",
  agent: "agent",
  other: "exec",
};
