import { useMemo, useState, type ReactNode } from 'react'
import clsx from 'clsx'
import { errorDetail } from '../../api/client'
import { useYearPoster, type PosterDesign } from '../../api/exports'
import { useIsMobile } from '../../hooks/useIsMobile'
import { useTheme } from '../../hooks/useTheme'
import { useToast } from '../../hooks/useToast'
import {
  POSTER_SIZES, boardCm, posterBoard, posterPdf, posterPng, posterScale, rasterize, svgUrl, type PosterSize,
} from '../../utils/poster'
import { saveBlob } from './download'
import Modal from './Modal'

type Format = 'png' | 'pdf'

const DESIGNS: { value: PosterDesign; label: string }[] = [
  { value: 'night', label: 'Night map' },
  { value: 'traces', label: 'Every trace' },
  { value: 'traces_sport', label: 'Traces by sport' },
  { value: 'every_year', label: 'Every year' },
]

const FORMATS: { value: Format; label: string }[] = [
  { value: 'png', label: 'PNG' },
  { value: 'pdf', label: 'PDF' },
]

const ACCENT = '#FF9F1A'

/** The year's 50 x 70 cm poster: the server builds it as one SVG, the browser draws it at
 *  print size, so the download takes no time on the server. */
export default function PosterDialog({ year, onClose }: { year: number; onClose: () => void }) {
  const { theme } = useTheme()
  const isLight = theme === 'light'
  const { toast } = useToast()
  const [design, setDesign] = useState<PosterDesign>('night')
  const [format, setFormat] = useState<Format>('png')
  const isMobile = useIsMobile()
  // Phones can't draw the sharp print: their canvases stop at about 16.7 megapixels.
  const [size, setSize] = useState<PosterSize>(isMobile ? 'print' : 'sharp')
  const [downloading, setDownloading] = useState(false)
  const poster = useYearPoster(year, design)
  const preview = useMemo(() => (poster.data ? svgUrl(poster.data) : null), [poster.data])
  const board = useMemo(() => (poster.data ? posterBoard(poster.data) : null), [poster.data])
  const dpi = POSTER_SIZES.find(s => s.value === size)!.dpi
  const scale = posterScale(dpi)

  async function handleDownload() {
    if (!poster.data) return
    setDownloading(true)
    try {
      const canvas = await rasterize(poster.data, scale)
      const blob = format === 'pdf' ? await posterPdf(canvas, scale) : await posterPng(canvas)
      canvas.width = 0
      saveBlob(blob, `year_poster_${year}_${design}_${dpi}dpi.${format}`)
      toast('Poster downloaded', 'success')
      onClose()
    } catch {
      toast(size === POSTER_SIZES[0].value
        ? 'This browser could not draw the poster'
        : 'This device could not draw the poster this big: pick a smaller size', 'error')
    } finally {
      setDownloading(false)
    }
  }

  return (
    <Modal onClose={onClose} className="max-w-lg max-h-[90vh]">
      <div className={clsx(
        'flex items-center justify-between px-5 py-4 border-b',
        isLight ? 'border-surface-700' : 'border-surface-600',
      )}>
        <div>
          <div className="eyebrow mb-0.5">Export</div>
          <h3 className="text-sm font-semibold tracking-tight text-fg-strong" style={{ letterSpacing: '-0.015em' }}>
            {year} poster
          </h3>
        </div>
        <button
          onClick={onClose}
          className={clsx(
            'w-7 h-7 rounded-md flex items-center justify-center transition-colors',
            isLight ? 'hover:bg-surface-700 text-gray-400' : 'hover:bg-surface-600 text-gray-500',
          )}
          aria-label="Close"
        >
          <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
            <path d="M1 1l12 12M13 1L1 13" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
          </svg>
        </button>
      </div>

      <div className="px-5 py-4 flex flex-col gap-5">
        <div className={clsx(
          'relative rounded-lg overflow-hidden border flex items-center justify-center h-[300px] sm:h-[420px]',
          isLight ? 'border-surface-600 bg-gray-50' : 'border-surface-600 bg-surface-900',
        )}>
          {preview && (
            <img
              src={preview}
              alt={`The ${year} poster, ${DESIGNS.find(d => d.value === design)?.label.toLowerCase()}`}
              className={clsx('h-full w-auto transition-opacity duration-200', poster.isFetching && 'opacity-40')}
            />
          )}
          {poster.isFetching && (
            <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 text-fg-subtle">
              <div className="w-5 h-5 border-2 border-current border-t-transparent rounded-full animate-spin" />
              <span className="eyebrow">Building the poster</span>
            </div>
          )}
          {poster.isError && !poster.isFetching && (
            <span className="text-xs text-center text-fg-subtle max-w-[32ch] px-4">
              {errorDetail(poster.error, 'The poster could not be built')}
            </span>
          )}
        </div>

        <Choice label="Design" options={DESIGNS} value={design} onChange={setDesign} />
        <Choice
          label="Size"
          options={POSTER_SIZES}
          value={size}
          onChange={setSize}
          detail={board && `${Math.round(board.width * scale)} × ${Math.round(board.height * scale)} px, `
            + `${dpi} dpi at ${boardCm(board.width)} × ${boardCm(board.height)} cm`}
        />
        <Choice label="Format" options={FORMATS} value={format} onChange={setFormat} />
      </div>

      <div className={clsx(
        'flex items-center justify-end gap-2 px-5 py-4 border-t',
        isLight ? 'border-surface-700' : 'border-surface-600',
      )}>
        <button onClick={onClose} className="btn">Cancel</button>
        <button
          onClick={handleDownload}
          disabled={downloading || !poster.data || poster.isFetching}
          className={clsx(
            'btn inline-flex items-center gap-1.5 text-[10px] uppercase font-semibold',
            (downloading || !poster.data || poster.isFetching) && 'opacity-50',
          )}
          style={{ letterSpacing: '0.15em', borderColor: ACCENT, color: ACCENT, boxShadow: `0 0 12px ${ACCENT}20` }}
        >
          {downloading ? (
            <svg className="w-3 h-3 animate-spin" fill="none" viewBox="0 0 24 24" aria-hidden="true">
              <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
              <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z" />
            </svg>
          ) : (
            <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M8 1v9M4 7l4 4 4-4M2 13h12" />
            </svg>
          )}
          <span>{downloading ? 'Drawing' : 'Download'}</span>
        </button>
      </div>
    </Modal>
  )
}

function Choice<T extends string>({ label, options, value, onChange, detail }: {
  label: string
  options: { value: T; label: string }[]
  value: T
  onChange: (value: T) => void
  detail?: ReactNode
}) {
  return (
    <div className="flex flex-col gap-1.5" role="group" aria-label={label}>
      <span className="eyebrow">{label}</span>
      <div className="flex flex-wrap gap-1">
        {options.map(option => (
          <button
            key={option.value}
            className="chip"
            data-active={value === option.value}
            aria-pressed={value === option.value}
            onClick={() => onChange(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
      {detail && <span className="text-[11px] text-fg-subtle">{detail}</span>}
    </div>
  )
}
