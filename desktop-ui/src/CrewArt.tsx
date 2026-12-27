// The crew's pictures and their states (docs/tasarim/roller). One table names the files: swap an
// animal there. A head is a crop of the same picture, so there is no second file to keep in step.
import { useEffect, useState, type CSSProperties } from "react";
import mainDark from "./crew/lider-koyu.webp";
import mainLight from "./crew/lider-acik.webp";
import workerDark from "./crew/isci-koyu.webp";
import workerLight from "./crew/isci-acik.webp";
import researcherDark from "./crew/arastirmaci-koyu.webp";
import researcherLight from "./crew/arastirmaci-acik.webp";
import designerDark from "./crew/tasarimci-koyu.webp";
import designerLight from "./crew/tasarimci-acik.webp";
import reviewerDark from "./crew/denetci-koyu.webp";
import reviewerLight from "./crew/denetci-acik.webp";
import { L } from "./texts";
import type { CrewRole, PartRole } from "./types";

interface Art {
  dark: string;
  light: string;
  /** Head crop: centre x, centre y, width, as fractions of the picture. */
  head: [number, number, number];
  /** Eyes: centre x, centre y, radius x, radius y, in pixels of the 1536x1024 picture. */
  eyes: [number, number, number, number][];
}

export const ART: Record<CrewRole, Art> = {
  main: { dark: mainDark, light: mainLight, head: [0.385, 0.095, 0.21], eyes: [[570, 66, 36, 26]] },
  worker: { dark: workerDark, light: workerLight, head: [0.425, 0.39, 0.22], eyes: [[654, 412, 88, 50]] },
  researcher: { dark: researcherDark, light: researcherLight, head: [0.449, 0.171, 0.195], eyes: [[714, 210, 74, 36]] },
  designer: { dark: designerDark, light: designerLight, head: [0.437, 0.155, 0.23], eyes: [[552, 136, 52, 52], [786, 172, 40, 46]] },
  reviewer: { dark: reviewerDark, light: reviewerLight, head: [0.36, 0.175, 0.24], eyes: [[497, 130, 60, 60], [660, 150, 60, 60]] },
};

export const ROLES = Object.keys(ART) as CrewRole[];

/** A part handed to another harness has no crew picture. */
const artOf = (role: PartRole): Art | undefined => (ART as Record<string, Art | undefined>)[role];

/** The theme's ground, as the app marks it on the root element. */
function useLight(): boolean {
  const read = () => document.documentElement.dataset.mode === "light";
  const [light, setLight] = useState(read);
  useEffect(() => {
    const watch = new MutationObserver(() => setLight(read()));
    watch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-mode"] });
    setLight(read());
    return () => watch.disconnect();
  }, []);
  return light;
}

/** Only the eyes of the dark print show through. */
function eyeMask(art: Art): CSSProperties {
  const image = art.eyes
    .map(([x, y, rx, ry]) => `radial-gradient(ellipse ${(rx / 15.36).toFixed(2)}% ${(ry / 10.24).toFixed(2)}% at ${(x / 15.36).toFixed(2)}% ${(y / 10.24).toFixed(2)}%, black 78%, transparent 100%)`)
    .join(", ");
  return { maskImage: image, WebkitMaskImage: image };
}

/** plain: printed. lit: working. half: stuck. eyes: waiting in the dark. */
export type PictureMod = "" | "lit" | "half" | "eyes";

export function Picture({ role, mod = "" }: { role: PartRole; mod?: PictureMod }) {
  const light = useLight();
  const art = artOf(role);
  if (!art) return null;
  const src = mod === "eyes" || !light ? art.dark : art.light;
  const alt = `${L("ROLE_CREW_LABELS", role)}: ${L("DESKTOP_CREW_ANIMALS", role)}`;
  const image = { loading: "lazy", decoding: "async", draggable: false, src } as const;
  return (
    <div className={`cr-pic ${mod}`}>
      {mod === "half" ? (
        <>
          <img {...image} alt={alt} style={{ filter: `url(#cr-line-${light ? "light" : "dark"})` }} className="line" />
          <img {...image} alt="" className="inked" />
          <i className="cut-line" />
        </>
      ) : (
        <img {...image} alt={alt} style={mod === "eyes" ? eyeMask(art) : undefined} />
      )}
    </div>
  );
}

export type HeadMod = "" | "lit" | "error" | "eyes" | "faded";

export function Head({ role, size = 32, mod = "" }: { role: PartRole; size?: 32 | 48; mod?: HeadMod }) {
  const light = useLight();
  const art = artOf(role);
  if (!art) return <span className={`cr-head s${size} none`} aria-hidden="true" />;
  const [x, y, width] = art.head;
  const zoom = 1 / width;
  const style: CSSProperties = {
    width: `${(zoom * 100).toFixed(1)}%`,
    left: `${((0.5 - x * zoom) * 100).toFixed(1)}%`,
    // The picture is 3:2, so its height is two thirds of its width.
    top: `${((0.5 - (y * zoom * 2) / 3) * 100).toFixed(1)}%`,
    ...(mod === "eyes" ? eyeMask(art) : {}),
  };
  return (
    <span className={`cr-head s${size} ${mod}`} role="img" aria-label={L("ROLE_CREW_LABELS", role)}>
      <img src={mod === "eyes" || !light ? art.dark : art.light} alt="" loading="lazy" decoding="async" draggable={false} style={style} />
      {(mod === "lit" || mod === "error") && <i />}
    </span>
  );
}

export type Tone = "hollow" | "live" | "ok" | "err" | "warn" | "muted";

/** A square lamp and its word, never colour alone. */
export function State({ tone, text }: { tone: Tone; text: string }) {
  return (
    <b className={`cr-state ${tone}`}>
      <i aria-hidden="true" />
      {text}
    </b>
  );
}

/** The contour prints of a stuck part: edges of the picture, in the theme's muted colour. */
export function CrewDefs() {
  const line = (id: string, matrix: string) => (
    <filter id={id} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
      <feColorMatrix type="matrix" values={matrix} />
      <feGaussianBlur stdDeviation="1.3" />
      <feComponentTransfer result="t">
        <feFuncA type="linear" slope="10" intercept="-2" />
      </feComponentTransfer>
      <feMorphology in="t" operator="erode" radius="1" result="e" />
      <feComposite in="t" in2="e" operator="out" result="edge" />
      <feFlood x="1%" y="1.5%" width="98%" height="97%" style={{ floodColor: "var(--muted)" }} />
      <feComposite in2="edge" operator="in" />
    </filter>
  );
  return (
    <svg className="cr-defs" width="0" height="0" aria-hidden="true" focusable="false">
      <defs>
        {line("cr-line-dark", "0 0 0 0 1  0 0 0 0 1  0 0 0 0 1  .9 .35 .1 0 -.13")}
        {line("cr-line-light", "0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  -.1 -.6 -.3 0 .9")}
      </defs>
    </svg>
  );
}
