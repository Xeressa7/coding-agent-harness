// The views one session has. The title bar shows two of them as tabs, the command palette reaches
// them all and the second pane can show any.
import type { View } from "./ctx";
import type { IconName } from "./ui";

export const VIEWS: { view: View; icon: IconName; text: string }[] = [
  { view: "work", icon: "work", text: "DESKTOP_VIEW_WORK" },
  { view: "crew", icon: "agent", text: "DESKTOP_VIEW_CREW" },
  { view: "changes", icon: "changes", text: "DESKTOP_TAB_REVIEW" },
  { view: "terminal", icon: "terminal", text: "DESKTOP_NAV_TERMINAL" },
  { view: "files", icon: "file", text: "DESKTOP_NAV_FILES" },
  { view: "timeline", icon: "history", text: "DESKTOP_VIEW_TIMELINE" },
  { view: "inside", icon: "spark", text: "DESKTOP_VIEW_INSIDE" },
  { view: "compare", icon: "panel", text: "DESKTOP_COMPARE_TITLE" },
];
