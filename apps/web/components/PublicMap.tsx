"use client";

import { useEffect, useRef } from "react";
import * as maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { BASEMAP_STYLE } from "@/lib/basemap";
import type { PublicScore } from "@/lib/publicApi";
import { SCORE_BAND } from "@/lib/format";

if (typeof window !== "undefined") maplibregl.setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");

/** The public Dust Score map: one marker per scored site, coloured by band, linking to its public page. */
export default function PublicMap({ center, boundary, sites }: {
  center: [number, number];
  boundary?: { type: "Polygon"; coordinates: number[][][] } | null;
  sites: PublicScore[];
}) {
  const el = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!el.current) return;
    const m = new maplibregl.Map({
      container: el.current,
      center,
      zoom: 12.6,
      attributionControl: { compact: true },
      style: BASEMAP_STYLE,
    });
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    if (boundary) {
      m.on("load", () => {
        m.addSource("ward", { type: "geojson", data: { type: "Feature", properties: {}, geometry: boundary } });
        m.addLayer({ id: "ward-line", type: "line", source: "ward", paint: { "line-color": "#A3A3A8", "line-width": 1.5, "line-dasharray": [3, 2], "line-opacity": 0.8 } });
      });
    }
    // Markers are links, so they work by keyboard and without the basemap.
    for (const s of sites) {
      const a = document.createElement("a");
      const band = SCORE_BAND[s.band as keyof typeof SCORE_BAND];
      a.href = `/s/${encodeURIComponent(s.site_id)}`;
      a.className = `pub-marker ${band?.tone ?? ""}${s.demo ? " demo" : ""}`;
      a.textContent = String(s.score);
      a.title = `${s.name}: Dust Score ${s.score}, ${band?.label ?? s.band}${s.demo ? " (demo site)" : ""}`;
      a.setAttribute("aria-label", a.title);
      new maplibregl.Marker({ element: a }).setLngLat([s.lon, s.lat]).addTo(m);
    }
    return () => m.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return <div ref={el} className="pub-map" />;
}
