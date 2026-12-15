// The start page: how the project stands and one box to start the next task. Every number comes
// from the open sessions, the session logs or git; with no data it says what to do, never a
// made-up value.
import { Composer } from "./Composer";
import { useApp } from "./ctx";
import { T } from "./texts";
import type { Home } from "./types";
import { Badge, Button, Card, Empty, Icon, Stat, useResource } from "./ui";

export function HomePage() {
  const app = useApp();
  const { data: home } = useResource<Home>("/api/home", {}, app.ticks.home);
  if (!home) return <div className="page" />;
  const git = home.project.git;
  return (
    <div className="page home">
      <header className="hero">
        <div>
          <h1>{home.greeting}</h1>
          <p className="muted">{home.sub}</p>
        </div>
        <Badge tone={home.badge.tone}>{home.badge.text}</Badge>
      </header>

      <Card className="ask">
        <h2 className="ask-title">{T("DESKTOP_HOME_ASK")}</h2>
        <Composer onSend={(text) => void app.start(text)} placeholder={T("DESKTOP_HOME_PLACEHOLDER")} rows={3} seed={app.seed} autoFocus />
        <div className="ask-foot">
          <button type="button" className="chip" onClick={() => app.go({ page: "settings" })} title={T("DESKTOP_MODEL_TIP")}>
            {home.model}
          </button>
          <button type="button" className="chip" onClick={app.connect}>
            {T("DESKTOP_CONN_DIALOG_OPEN")}
          </button>
        </div>
      </Card>

      <div className="chips wrap">
        {home.suggestions.map((s) => (
          <button key={s.label} type="button" className="chip" onClick={() => app.suggest(s.prompt)}>
            {s.label}
          </button>
        ))}
      </div>

      <div className="stats">
        <Stat value={home.stats.projects} label={T("DESKTOP_STAT_PROJECTS")} />
        <Stat value={home.stats.open} label={T("DESKTOP_STAT_OPEN")} />
        <Stat value={home.stats.running} label={T("DESKTOP_STAT_RUNNING")} />
        <Stat value={home.stats.done} label={T("DESKTOP_STAT_DONE")} />
        <Stat value={home.stats.problems} label={T("DESKTOP_STAT_PROBLEMS")} />
      </div>

      <div className="two">
        <Card title={T("DESKTOP_PROJECT_TITLE")}>
          <strong>{home.project.name}</strong>
          <p className="muted small break">{home.project.path}</p>
          {git ? (
            <>
              <p>
                <Icon name="branch" size={14} /> {git.line}
              </p>
              {git.changed.length > 0 && (
                <ul className="plain small muted">
                  {git.changed.slice(0, 6).map((p) => (
                    <li key={p} className="break">{p}</li>
                  ))}
                </ul>
              )}
            </>
          ) : (
            <p className="muted small">{T("DESKTOP_NO_GIT")}</p>
          )}
          <p className="muted small">{home.project.sessions}</p>
          <Button kind="link" onClick={() => app.go({ page: "projects" })}>
            {T("DESKTOP_ALL_PROJECTS")}
          </Button>
        </Card>
        <Card title={T("DESKTOP_ACTIVITY_TITLE")}>
          {home.activity.length === 0 ? (
            <Empty title={T("DESKTOP_ACTIVITY_EMPTY_TITLE")} text={T("DESKTOP_ACTIVITY_EMPTY_TEXT")} />
          ) : (
            <ul className="plain tasks-list">
              {home.activity.map((task) => (
                <li key={task.key + task.text}>
                  <button type="button" className="task" onClick={() => void app.openSaved(task.key)}>
                    <span className={`dot ${task.kind}`} aria-hidden="true" />
                    <span className="task-text">
                      <span>{task.text}</span>
                      <span className="muted small">{task.meta}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
