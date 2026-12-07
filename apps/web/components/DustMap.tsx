"use client";

import { mapCode } from "@/lib/sites";
import { stationShort } from "@/lib/mapHours";
import { useEffect, useMemo, useRef, useState } from "react";
import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, Map as MLMap } from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
import type { MapNode, Receptor, Site, Station, Status } from "@/lib/queries";
import { dayHour } from "@/lib/format";

export interface MapHour {
  ts: string;
  wind: { speed: number; dir: number; blh: number } | null;
  plumes: { site_id: string; geometry: GeoJSON.Polygon; max_conc: number }[];
  status: Record<string, Status>;
  // Each station's back-trajectory this hour (the first 24, which the inspection ranking reads), the sites they pass
  // when a spike is likely, and the ward's chance of PM10 above 100; null past the ranking's hours.
  paths: { station_id: string; geometry: GeoJSON.LineString; counted: boolean }[];
  upwind: string[];
  p: number | null;
}

if (typeof window !== "undefined") maplibregl.setWorkerUrl("/maplibre/maplibre-gl-worker.mjs");

const STATUS_COLOR: Record<Status, string> = { go: "#6CC59A", caution: "#E0A245", avoid: "#EB6E5B" };
const COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];

function pathNote(h: MapHour, stored: boolean): string {
  if (!stored) return "This run stored no air paths to the stations; runs from now on do.";
  if (h.p == null) return "Air paths cover the first 24 hours, the ones the inspection ranking reads.";
  const chance = `${Math.round(h.p * 100)}% chance of PM10 above 100 µg/m³ this hour`;
  return h.paths.some((p) => p.counted)
    ? `${chance}, so it counts: a ringed site is upwind of the station whose line passes it, as on Inspect today.`
    : `Only a ${chance}, under the 40% the ranking counts, so no site is ringed.`;
}

export default function DustMap({ center, sites, receptors, stations, nodes, hours, boundary }: {
  nodes: MapNode[];
  center: [number, number];
  boundary?: { type: "Polygon"; coordinates: number[][][] } | null;
  sites: Site[];
  receptors: Receptor[];
  stations: Station[];
  hours: MapHour[];
}) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<MLMap | null>(null);
  const [ready, setReady] = useState(false);
  const [i, setI] = useState(0);
  const [playing, setPlaying] = useState(false);
  const h = hours[i];

  useEffect(() => {
    if (!el.current) return;
    const m = new maplibregl.Map({
      container: el.current,
      center,
      zoom: 13.3,
      attributionControl: { compact: true },
      // OpenFreeMap: free OSM vector tiles, no API key (CARTO's basemaps started requiring one in 2026).
      style: "https://tiles.openfreemap.org/styles/dark",
    });
    m.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    m.on("load", () => {
      if (boundary) {  // the ward's real boundary (OpenStreetMap), a quiet dashed outline under everything
        m.addSource("ward", { type: "geojson", data: { type: "Feature", properties: {}, geometry: boundary } });
        m.addLayer({ id: "ward-line", type: "line", source: "ward", paint: { "line-color": "#A3A3A8", "line-width": 1.5, "line-dasharray": [3, 2], "line-opacity": 0.8 } });
      }
      m.addSource("plumes", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "plume-fill", type: "fill", source: "plumes", paint: { "fill-color": "#E0A245", "fill-opacity": ["interpolate", ["linear"], ["get", "max_conc"], 50, 0.18, 500, 0.4] } });
      m.addLayer({ id: "plume-line", type: "line", source: "plumes", paint: { "line-color": "#E0A245", "line-width": 1, "line-opacity": 0.6 } });
      // Where the air reaching each station came from over the last 3 hours: station teal, faint in hours that don't count.
      m.addSource("paths", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "paths", type: "line", source: "paths", layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#86BDB9", "line-width": 2, "line-dasharray": [2, 1.5], "line-opacity": ["case", ["get", "counted"], 0.9, 0.35] } });

      m.addSource("receptors", {
        type: "geojson",
        data: { type: "FeatureCollection", features: receptors.map((r) => ({ type: "Feature", properties: { name: r.name, kind: r.kind }, geometry: { type: "Point", coordinates: [r.lon, r.lat] } })) },
      });
      // Estimated homes (one dot per ~250 m cell) sit quietly under the schools and hospitals.
      m.addLayer({ id: "homes", type: "circle", source: "receptors", filter: ["==", ["get", "kind"], "housing"], paint: { "circle-radius": ["interpolate", ["linear"], ["zoom"], 12, 1.5, 16, 4], "circle-color": "#6F6F75", "circle-opacity": 0.7 } });
      m.addLayer({ id: "receptors", type: "circle", source: "receptors", filter: ["!=", ["get", "kind"], "housing"], paint: { "circle-radius": 5, "circle-color": "#F2F2F2", "circle-stroke-color": "#0B0B0C", "circle-stroke-width": 2 } });
      m.addLayer({ id: "receptor-labels", type: "symbol", source: "receptors", minzoom: 14, filter: ["!=", ["get", "kind"], "housing"], layout: { "text-field": ["get", "name"], "text-size": 11, "text-offset": [0, 1.2], "text-anchor": "top", "text-optional": true, "text-font": ["Noto Sans Regular"] }, paint: { "text-color": "#A3A3A8", "text-halo-color": "#0B0B0C", "text-halo-width": 1.5 } });

      m.addSource("stations", {
        type: "geojson",
        data: { type: "FeatureCollection", features: stations.map((s) => ({ type: "Feature", properties: { name: stationShort(s.name) }, geometry: { type: "Point", coordinates: [s.lon, s.lat] } })) },
      });
      m.addLayer({ id: "stations", type: "circle", source: "stations", paint: { "circle-radius": 6, "circle-color": "#86BDB9", "circle-stroke-color": "#0B0B0C", "circle-stroke-width": 2 } });
      m.addLayer({ id: "station-labels", type: "symbol", source: "stations", layout: { "text-field": ["get", "name"], "text-size": 11, "text-offset": [0, 1.1], "text-anchor": "top", "text-optional": true, "text-font": ["Noto Sans Regular"] }, paint: { "text-color": "#86BDB9", "text-halo-color": "#0B0B0C", "text-halo-width": 1.5 } });
      m.addSource("nodes", {
        type: "geojson",
        data: { type: "FeatureCollection", features: nodes.map((n) => ({ type: "Feature", properties: { name: n.name, status: n.status }, geometry: { type: "Point", coordinates: [n.lon, n.lat] } })) },
      });
      m.addLayer({ id: "nodes", type: "circle", source: "nodes", paint: { "circle-radius": 5, "circle-color": "#0B0B0C", "circle-stroke-width": 2, "circle-stroke-color": ["match", ["get", "status"], "live", "#86BDB9", "#6F6F75"] } });

      m.addSource("sites", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "site-upwind", type: "circle", source: "sites", filter: ["get", "upwind"], paint: { "circle-radius": 16, "circle-opacity": 0, "circle-stroke-color": "#F2F2F2", "circle-stroke-width": 2 } });
      m.addLayer({ id: "sites", type: "circle", source: "sites", paint: { "circle-radius": 11, "circle-color": ["get", "color"], "circle-stroke-color": "#0B0B0C", "circle-stroke-width": 3 } });
      m.addLayer({ id: "site-labels", type: "symbol", source: "sites", layout: { "text-field": ["get", "code"], "text-size": 12, "text-font": ["Noto Sans Bold"], "text-allow-overlap": true }, paint: { "text-color": "#0B0B0C" } });
      setReady(true);
    });
    map.current = m;
    return () => m.remove();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const m = map.current;
    if (!ready || !m || !h) return;
    (m.getSource("plumes") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: h.plumes.map((p) => ({ type: "Feature", properties: { site_id: p.site_id, max_conc: p.max_conc }, geometry: p.geometry })),
    });
    (m.getSource("paths") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: h.paths.map((p) => ({ type: "Feature", properties: { station_id: p.station_id, counted: p.counted }, geometry: p.geometry })),
    });
    (m.getSource("sites") as GeoJSONSource).setData({
      type: "FeatureCollection",
      features: sites.map((s) => ({
        type: "Feature",
        properties: { id: s.id, code: mapCode(s.id), color: STATUS_COLOR[h.status[s.id] ?? "go"], upwind: h.upwind.includes(s.id) },
        geometry: { type: "Point", coordinates: [s.lon, s.lat] },
      })),
    });
  }, [ready, h, sites]);

  useEffect(() => {
    if (!playing) return;
    const t = setInterval(() => setI((x) => (x + 1 < hours.length ? x + 1 : (setPlaying(false), x))), 650);
    return () => clearInterval(t);
  }, [playing, hours.length]);

  const counts = useMemo(() => {
    const c = { go: 0, caution: 0, avoid: 0 };
    if (h) Object.values(h.status).forEach((s) => (c[s] += 1));
    return c;
  }, [h]);

  if (!hours.length) return <div className="empty">No forecast hours in this run.</div>;

  return (
    <div>
      <div style={{ display: "flex", alignItems: "center", gap: 14, padding: "12px 18px 8px", flexWrap: "wrap" }}>
        <button className="btn" onClick={() => setPlaying((p) => !p)} aria-label={playing ? "Pause" : "Play the next 48 hours"}>
          {playing ? "Pause" : "Play"}
        </button>
        <span className="tab" style={{ font: "400 22px/1 var(--f-ui)", minWidth: 120 }}>{dayHour(h.ts)}</span>
        <input type="range" min={0} max={hours.length - 1} value={i} onChange={(e) => setI(Number(e.target.value))}
          aria-label="Forecast hour" style={{ flex: 1, minWidth: 160, accentColor: "#E0A245" }} />
      </div>
      <div ref={el} style={{ height: 470, margin: "0 12px", borderRadius: 14, overflow: "hidden", border: "1px solid var(--line)" }} />
      <div style={{ display: "flex", gap: 18, flexWrap: "wrap", padding: "10px 18px 16px", fontSize: 12.5, color: "var(--text-2)" }}>
        <span>{h.wind ? `Wind ${h.wind.speed.toFixed(1)} m/s from ${COMPASS[Math.round((h.wind.dir % 360) / 22.5) % 16]} · mixing layer ${Math.round(h.wind.blh)} m` : "No weather for this hour"}</span>
        <span style={{ marginLeft: "auto" }}><i className="dot" style={{ background: STATUS_COLOR.avoid }} /> Avoid {counts.avoid}</span>
        <span><i className="dot" style={{ background: STATUS_COLOR.caution }} /> Caution {counts.caution}</span>
        <span><i className="dot" style={{ background: STATUS_COLOR.go }} /> Go {counts.go}</span>
        <span><i className="dot" style={{ background: "#F2F2F2" }} /> School, hospital</span>
        <span><i className="dot" style={{ background: "#6F6F75" }} /> Homes</span>
        <span><i className="dot" style={{ background: "#86BDB9" }} /> Station</span>
        {nodes.length > 0 && <span><i className="dot" style={{ background: "#0B0B0C", boxShadow: "inset 0 0 0 2px #86BDB9" }} /> DustTrace Node</span>}
        <span><i className="dot" style={{ background: "#E0A245", opacity: 0.4 }} /> Plume above 25 µg/m³ added</span>
        <span><i style={{ display: "inline-block", width: 18, borderTop: "2px dashed #86BDB9", verticalAlign: 3, marginRight: 6 }} />Air reaching a station, last 3 h</span>
        <span><i className="dot" style={{ background: "transparent", boxShadow: "inset 0 0 0 2px #F2F2F2" }} /> Site near the air&apos;s path (within about 1 km)</span>
      </div>
      <p className="small muted" style={{ margin: 0, padding: "0 18px 16px" }}>{pathNote(h, hours.some((x) => x.p != null))}</p>
    </div>
  );
}
