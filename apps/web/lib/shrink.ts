import { fitWithin, PHOTO_MAX_BYTES } from "./photo";

// Redraw the photo at 1280 px on its longest side as a JPEG. A canvas carries no EXIF, so the phone's
// location tags and camera details never leave the device.
export async function shrink(file: File): Promise<Blob> {
  const img = await createImageBitmap(file, { imageOrientation: "from-image" });
  const { width, height } = fitWithin(img.width, img.height);
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  canvas.getContext("2d")!.drawImage(img, 0, 0, width, height);
  img.close();
  for (const quality of [0.82, 0.6]) {
    const blob = await new Promise<Blob | null>((ok) => canvas.toBlob(ok, "image/jpeg", quality));
    if (blob && blob.size <= PHOTO_MAX_BYTES) return blob;
  }
  throw new Error("photo too large");
}
