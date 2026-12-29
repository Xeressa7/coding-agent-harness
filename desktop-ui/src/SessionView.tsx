// One session: the view in front and, when chosen in the title bar, a second one beside it. The
// session's name and its tabs live in the title bar, its state and numbers in the work view.
import { ChangesView } from "./ChangesView";
import { CompareView } from "./CompareView";
import { CrewView } from "./CrewView";
import type { View } from "./ctx";
import { FilesView } from "./FilesView";
import { InsideView } from "./InsideView";
import { useSide } from "./side";
import { TimelineView } from "./TimelineView";
import { TerminalView } from "./TerminalView";
import type { Session } from "./types";
import { WorkView } from "./WorkView";

export function SessionView({ session, view }: { session: Session; view: View }) {
  const side = useSide();
  const second = side && side !== view ? side : "";
  const pane = (which: View) => (
    <>
      {which === "work" && <WorkView session={session} />}
      {which === "crew" && <CrewView session={session} />}
      {which === "changes" && <ChangesView session={session} />}
      {which === "terminal" && <TerminalView session={session} />}
      {which === "files" && <FilesView />}
      {which === "inside" && <InsideView session={session} />}
      {which === "timeline" && <TimelineView session={session} />}
      {which === "compare" && <CompareView session={session} />}
    </>
  );

  return (
    <div className="session-view">
      <div className={`session-body ${second ? "two" : ""}`}>
        <div className="pane">{pane(view)}</div>
        {second && <div className="pane side-pane">{pane(second)}</div>}
      </div>
    </div>
  );
}
