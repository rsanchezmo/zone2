import { useQuery } from '@tanstack/react-query';
import api from './client';

export type PosterDesign = 'night' | 'traces' | 'traces_sport' | 'every_year';

/** The year's 50 x 70 cm poster as one SVG, which the browser draws to PNG or PDF (utils/poster.ts). */
export function useYearPoster(year: number, design: PosterDesign) {
  return useQuery<string>({
    queryKey: ['year-poster', year, design],
    // No responseType: axios then hands the SVG over as text and still parses an error's JSON detail.
    queryFn: () => api.get('/exports/year-poster', { params: { year, design } }).then(r => r.data),
    retry: false,
    gcTime: 5 * 60_000,
    meta: { inlineError: true },
  });
}
