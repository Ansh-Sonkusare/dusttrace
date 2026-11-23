import QRCode from "qrcode";

// The QR code for a site's board: an SVG that opens the site's public page.
export const siteQrSvg = (base: string, id: string) =>
  QRCode.toString(`${base}/s/${encodeURIComponent(id)}`, { type: "svg", margin: 2, errorCorrectionLevel: "M" });
