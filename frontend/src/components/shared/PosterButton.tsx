import { lazy, Suspense, useState } from 'react'

const PosterDialog = lazy(() => import('./PosterDialog'))

/** Opens the year poster export; the dialog loads on the first open. */
export default function PosterButton({ year }: { year: number }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        onClick={() => setOpen(true)}
        className="btn inline-flex items-center gap-1.5 text-[10px] uppercase"
        style={{ letterSpacing: '0.15em' }}
        aria-label={`Export the ${year} poster`}
      >
        <svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M8 1v9M4 7l4 4 4-4M2 13h12" />
        </svg>
        <span className="font-semibold">Poster</span>
      </button>
      {open && (
        <Suspense fallback={null}>
          <PosterDialog year={year} onClose={() => setOpen(false)} />
        </Suspense>
      )}
    </>
  )
}
