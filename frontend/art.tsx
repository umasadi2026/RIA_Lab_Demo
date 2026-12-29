import { memo } from "react";
export function Brand() {
  return (
    <span className="brand">
      <svg viewBox="0 0 60 60" width="44">
        <defs>
          <linearGradient id="blue" x2="1" y2="1">
            <stop stopColor="#00ceff" />
            <stop offset=".5" stopColor="#0554eb" />
            <stop offset="1" stopColor="#7626df" />
          </linearGradient>
        </defs>
        {[25, 85, 145].map((a) => (
          <rect
            key={a}
            x="5"
            y="17"
            width="50"
            height="26"
            rx="13"
            fill="none"
            stroke="url(#blue)"
            strokeWidth="7"
            transform={"rotate(" + a + " 30 30)"}
          />
        ))}
      </svg>
      SemantiQ Weave
    </span>
  );
}
export const Wave = memo(function Wave({ large = false }: { large?: boolean }) {
  const paths = large
    ? [
        "M-120 519 C160 275 240 590 407 186 S650 320 870 40",
        "M950 453 C580 190 465 55 322 205 S504 435 562 192 S414 -18 377 116 S653 464 938 226",
        "M925 175 C540 -80 610 548 170 300 C54 235 352 168 544 369 S749 455 969 301",
        "M-90 584 C156 363 274 518 383 285 S703 86 966 235",
      ]
    : [
        "M-50 177 Q110 -12 285 72 T620 63 T943 -45",
        "M72 170 C400 -105 592 243 877 -50",
        "M184 169 C493 -176 510 250 944 -65",
      ];
  return (
    <svg
      aria-hidden="true"
      className={large ? "heroArt" : "wave"}
      viewBox={large ? "0 -56 800 576" : "0 0 840 140"}
      preserveAspectRatio="none"
    >
      <defs>
        <linearGradient id="silk">
          <stop stopColor="#04beff" />
          <stop offset=".35" stopColor="#0051f5" />
          <stop offset=".66" stopColor="#5932e1" />
          <stop offset="1" stopColor="#c75aff" />
        </linearGradient>
      </defs>
      {paths.map((d, i) => (
        <g key={d}>
          {Array.from({ length: 84 }, (_, j) => {
            const u = j / 83 - 0.5;
            const transform =
              "translate(" +
              u * (i % 2 ? -1 : 1) * (large ? 56 : 16) +
              " " +
              u * (large ? 88 : 34) +
              ")";
            return (
              <g key={j} transform={transform} fill="none">
                <path
                  d={d}
                  stroke="url(#silk)"
                  strokeWidth={large ? 3.5 : 1.6}
                />
                <path
                  d={d}
                  stroke={u < -0.12 ? "white" : "#21004f"}
                  strokeWidth={large ? 2.2 : 1}
                  opacity={0.09 + Math.cos((j - 4) / 18) ** 2 * 0.44}
                />
                <path
                  d={d}
                  stroke="white"
                  strokeWidth={large ? 0.6 : 0.3}
                  opacity={j % 4 === 0 ? 0.8 : 0.15}
                />
              </g>
            );
          })}
        </g>
      ))}
    </svg>
  );
});
