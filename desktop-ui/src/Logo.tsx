// A provider's mark: a one-colour SVG from src/logos/<provider>.svg, drawn with the text colour so
// every theme fits it and nothing is fetched. A provider without a file gets its initial in a circle.
const files = import.meta.glob("./logos/*.svg", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

export function Logo({ name, title }: { name: string; title: string }) {
  const svg = files[`./logos/${name}.svg`];
  if (svg) return <span className="logo" aria-hidden="true" dangerouslySetInnerHTML={{ __html: svg }} />;
  return (
    <span className="logo initial" aria-hidden="true">
      {title.charAt(0)}
    </span>
  );
}
