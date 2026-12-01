import { api } from '@/lib/api'

export type MonitorThresholds = {
  price_percent: number | null
  bsr_positions: number | null
  search_positions: number | null
  stale_hours: number
}

export type MonitorTarget = {
  id: string
  asin: string
  keyword: string
  source_url: string
  site: 'US'
  enabled: boolean
  next_at: string
  thresholds: MonitorThresholds
}

export type MonitorSample = {
  scheduled_at: string
  observed_at: string
  source_url: string
  status: 'observed' | 'partial' | 'failed'
  issue: string | null
  issue_code: string | null
  price: number | null
  currency: string | null
  list_price: number | null
  featured_price: number | null
  promotion: string | null
  rating_count: number | null
  first_available: string | null
  bsr: { category_key: string; category: string; rank: number }[]
  search_rank: number | null
  search_sample_count: number | null
  sponsored: boolean | null
  alerts: { metric: 'price' | 'bsr' | 'search'; label: string; previous: number; current: number; change: number; threshold: number; baseline_at: string }[]
}

export type MonitorHistory = { target: MonitorTarget; samples: MonitorSample[]; last_observed_at: string | null; stale: boolean }

const endpoint = '/v1/research/amazon/monitors'

export const amazonMonitor = {
  list: () => api.get<MonitorTarget[]>(endpoint),
  create: (data: { source: string; keyword: string }) => api.post<MonitorTarget>(endpoint, data),
  history: (id: string) => api.get<MonitorHistory>(endpoint + '/' + id),
  setEnabled: (id: string, enabled: boolean) => api.put<MonitorTarget>(endpoint + '/' + id, { enabled }),
  setThresholds: (id: string, thresholds: MonitorThresholds) => api.put<MonitorTarget>(endpoint + '/' + id + '/thresholds', thresholds),
  remove: (id: string) => api.delete<void>(endpoint + '/' + id),
}
