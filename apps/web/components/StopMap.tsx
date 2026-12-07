"use client";

import { useEffect, useRef } from "react";
import * as maplibregl from "maplibre-gl";
import type { Map as MLMap, StyleSpecification } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import { BASEMAP_STYLE } from "@/lib/basemap";
import type { Point } from "@/lib/officer";

if (typeof window !== "undefined") maplibregl.setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");

export interface MapStop extends Point { site_id: string; label: string }

// With no signal the basemap can't load: a plain panel still carries the ward outline, the route and the stops.
const BARE: StyleSpecification = { version: 8, sources: {}, layers: [{ id: "bare", type: "background", paint: { "background-color": "#141416" } }] };

// Today's stops for the officer: numbered in visiting order with the route from the start. Lighter than DustMap (no
// plumes or forecast hours), so it opens quickly on a phone. The numbers are HTML markers linking to each stop's card,
// so they show without the basemap's fonts and can be tapped.
export default function StopMap({ start, stops, boundary, done }: {
  start: Point;
  stops: MapStop[];
  boundary: { type: "Polygon"; coordinates: number[][][] } | null;
  done: string[];
}) {
  const el = useRef<HTMLDivElement>(null);
  const pins = useRef<HTMLAnchorElement[]>([]);

  useEffect(() => {
    if (!el.current) return;
    const m: MLMap = new maplibregl.Map({
      container: el.current,
      center: [start.lon, start.lat],
      zoom: 13,
      attributionControl: { compact: true },
      style: BASEMAP_STYLE,
    });
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    const bounds = new maplibregl.LngLatBounds();
    [start, ...stops].forEach((p) => bounds.extend([p.lon, p.lat]));
    m.fitBounds(bounds, { padding: 36, maxZoom: 15, duration: 0 });

    const home = document.createElement("span");
    home.className = "start-pin";
    home.title = "Start: the middle of the ward";
    new maplibregl.Marker({ element: home }).setLngLat([start.lon, start.lat]).addTo(m);
    pins.current = stops.map((s, i) => {
      const a = document.createElement("a");
      a.href = `#stop-${s.site_id}`;
      a.className = "stop-pin tab";
      a.textContent = String(i + 1);
      a.dataset.site = s.site_id;
      a.setAttribute("aria-label", `Stop ${i + 1}: ${s.label}`);
      new maplibregl.Marker({ element: a }).setLngLat([s.lon, s.lat]).addTo(m);
      return a;
    });

    const overlays = () => {
      if (m.getSource("route")) return;
      if (boundary) {
        m.addSource("ward", { type: "geojson", data: { type: "Feature", properties: {}, geometry: boundary } });
        m.addLayer({ id: "ward-line", type: "line", source: "ward", paint: { "line-color": "#A3A3A8", "line-width": 1.5, "line-dasharray": [3, 2], "line-opacity": 0.8 } });
      }
      m.addSource("route", { type: "geojson", data: { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: [start, ...stops].map((p) => [p.lon, p.lat]) } } });
      m.addLayer({ id: "route", type: "line", source: "route", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": "#F2F2F2", "line-width": 2, "line-opacity": 0.55 } });
    };
    // The credit starts open on a narrow map and covers much of it; start it folded (the "i" button opens it).
    const fold = () => el.current?.querySelector(".maplibregl-compact-show")?.classList.remove("maplibregl-compact-show");
    let styled = false;
    m.on("load", () => { styled = true; overlays(); fold(); });
    m.on("error", () => {
      if (styled) return;
      styled = true;
      m.setStyle(BARE);
      m.once("style.load", () => { overlays(); fold(); });
    });
    return () => m.remove();
    // The stops are fixed for the page; a new list comes with a new page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    pins.current.forEach((a) => a.classList.toggle("done", done.includes(a.dataset.site ?? "")));
  }, [done]);

  return <div ref={el} className="stop-map" />;
}
