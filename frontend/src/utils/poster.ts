/** The year poster (one SVG from /api/exports/year-poster) drawn at print size in the browser. */

/** The poster's pixels are CSS pixels, 96 to the inch: 1890 x 2646 is 50 x 70 cm. */
const PX_PER_INCH = 96

export type PosterSize = 'screen' | 'print' | 'sharp'

/** Phones cap a canvas at about 16.7 megapixels: 150 dpi fits (12 MP), 300 dpi doesn't (49 MP). */
export const POSTER_SIZES: { value: PosterSize; label: string; dpi: number }[] = [
  { value: 'screen', label: 'Screen', dpi: PX_PER_INCH },
  { value: 'print', label: 'Print', dpi: 150 },
  { value: 'sharp', label: 'Sharp print', dpi: 300 },
]

export function posterScale(dpi: number): number {
  return dpi / PX_PER_INCH
}

/** The poster's own size in pixels, read from its root element. */
export function posterBoard(svg: string): { width: number; height: number } | null {
  const root = /<svg\b[^>]*>/.exec(svg)?.[0] ?? ''
  const width = Number(/\swidth="(\d+)"/.exec(root)?.[1])
  const height = Number(/\sheight="(\d+)"/.exec(root)?.[1])
  return width && height ? { width, height } : null
}

export function boardCm(px: number): number {
  return Math.round(px / PX_PER_INCH * 2.54)
}

/** An SVG as an image URL. A data URL, not a blob URL: Chrome taints a canvas that drew
 *  an SVG holding HTML from a blob URL, and a tainted canvas can't be saved. */
export function svgUrl(svg: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
}

export async function rasterize(svg: string, scale: number): Promise<HTMLCanvasElement> {
  const img = new Image()
  img.src = svgUrl(svg)
  await img.decode()
  const canvas = document.createElement('canvas')
  canvas.width = Math.round(img.naturalWidth * scale)
  canvas.height = Math.round(img.naturalHeight * scale)
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('No 2D canvas')
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
  // A canvas past the device's limit can draw nothing without an error, and the poster's
  // background is opaque: a transparent corner means a blank file.
  if (ctx.getImageData(0, 0, 1, 1).data[3] === 0) throw new Error('The canvas drew nothing')
  return canvas
}

function encode(canvas: HTMLCanvasElement, type: string, quality?: number): Promise<Blob> {
  return new Promise((resolve, reject) => canvas.toBlob(
    blob => (blob ? resolve(blob) : reject(new Error(`The canvas could not be encoded as ${type}`))), type, quality,
  ))
}

export function posterPng(canvas: HTMLCanvasElement): Promise<Blob> {
  return encode(canvas, 'image/png')
}

/** A one-page PDF of the picture at the poster's size. A picture rather than vector pages:
 *  viewers and print shops draw the poster's soft fades and masks with seams. */
export async function posterPdf(canvas: HTMLCanvasElement, scale: number): Promise<Blob> {
  const jpeg = new Uint8Array(await (await encode(canvas, 'image/jpeg', 0.95)).arrayBuffer())
  const toPoints = (px: number) => (px / scale / PX_PER_INCH * 72).toFixed(2)
  return jpegPdf(jpeg, canvas.width, canvas.height, toPoints(canvas.width), toPoints(canvas.height))
}

/** A PDF whose one page is the JPEG, embedded as it is (DCTDecode). */
function jpegPdf(jpeg: Uint8Array<ArrayBuffer>, width: number, height: number, w: string, h: string): Blob {
  const text = new TextEncoder()
  const chunks: Uint8Array<ArrayBuffer>[] = []
  let size = 0
  const add = (part: string | Uint8Array<ArrayBuffer>) => {
    const bytes = typeof part === 'string' ? text.encode(part) : part
    chunks.push(bytes)
    size += bytes.length
  }
  const draw = text.encode(`q ${w} 0 0 ${h} 0 0 cm /Im0 Do Q`)
  const objects: [string, Uint8Array<ArrayBuffer>?][] = [
    ['<< /Type /Catalog /Pages 2 0 R >>'],
    ['<< /Type /Pages /Kids [3 0 R] /Count 1 >>'],
    [`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${w} ${h}] /Resources << /XObject << /Im0 4 0 R >> >> /Contents 5 0 R >>`],
    [`<< /Type /XObject /Subtype /Image /Width ${width} /Height ${height} /ColorSpace /DeviceRGB /BitsPerComponent 8 `
      + `/Filter /DCTDecode /Length ${jpeg.length} >>`, jpeg],
    [`<< /Length ${draw.length} >>`, draw],
  ]
  // The comment's high bytes mark the file as binary for tools that sniff it.
  add('%PDF-1.4\n')
  add(new Uint8Array([0x25, 0xe2, 0xe3, 0xcf, 0xd3, 0x0a]))
  const offsets = objects.map(([dict, stream], i) => {
    const offset = size
    add(`${i + 1} 0 obj\n${dict}\n`)
    if (stream) {
      add('stream\n')
      add(stream)
      add('\nendstream\n')
    }
    add('endobj\n')
    return offset
  })
  const xref = size
  add(`xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`)
  for (const offset of offsets) add(`${String(offset).padStart(10, '0')} 00000 n \n`)
  add(`trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`)
  return new Blob(chunks, { type: 'application/pdf' })
}
