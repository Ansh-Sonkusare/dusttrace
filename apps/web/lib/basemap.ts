// The basemap under every map. Online it is OpenFreeMap's dark vector style: free OSM tiles, no API key
// (CARTO's basemaps started requiring one in 2026). The offline demo kit (scripts/offline-demo.sh) builds the
// console with NEXT_PUBLIC_DUSTTRACE_BASEMAP set to an extract of the pilot wards served from public/offline/,
// so maps draw with no network. Every map takes its style from here.
export const OPENFREEMAP_DARK = "https://tiles.openfreemap.org/styles/dark";

export const basemapStyle = (offline: string | undefined) => offline || OPENFREEMAP_DARK;

export const BASEMAP_STYLE = basemapStyle(process.env.NEXT_PUBLIC_DUSTTRACE_BASEMAP);
