import { defineStore } from 'pinia'
import { ref } from 'vue'
import { dashboardApi, apiError } from '@/services/api'

export interface DashboardStats {
  total_packets: number
  packets_24h: number
  active_clients: number
  active_leagues: number
  pending_alerts: number
  processing_runs_24h: number
}

export interface ActivityItem {
  id: number
  type: string
  description: string
  timestamp: string
  client_name?: string
  filename?: string
  league_name?: string
  route?: string
  details?: Record<string, unknown>
}

export interface AlertSummary {
  id: number
  league_name: string
  source: string
  dest: string
  expected_sequence: number
  detected_at: string
}

export interface ChartData {
  labels: string[]
  data: number[]
}

export const useDashboardStore = defineStore('dashboard', () => {
  // State
  const stats = ref<DashboardStats | null>(null)
  const activity = ref<ActivityItem[]>([])
  const alerts = ref<AlertSummary[]>([])
  const activityChart = ref<ChartData | null>(null)
  const leagueChart = ref<ChartData | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)

  // Actions
  // Only the newest call may fill the store: since #369 the hub answers
  // these reads in parallel, so an older, slower answer can land last (#397).
  let dashboardGeneration = 0
  let statsGeneration = 0
  let activityGeneration = 0

  async function loadDashboard(): Promise<void> {
    const mine = ++dashboardGeneration
    // A full load answers for the parts too.
    statsGeneration++
    activityGeneration++
    loading.value = true
    error.value = null

    try {
      const response = await dashboardApi.getFull()
      if (mine !== dashboardGeneration) return
      const data = response.data

      stats.value = data.stats
      activity.value = data.activity
      alerts.value = data.alerts
      activityChart.value = data.activity_chart
      leagueChart.value = data.league_chart
    } catch (err: unknown) {
      if (mine === dashboardGeneration) error.value = apiError(err, 'Failed to load dashboard')
    } finally {
      if (mine === dashboardGeneration) loading.value = false
    }
  }

  async function loadStats(): Promise<void> {
    const mine = ++statsGeneration
    try {
      const response = await dashboardApi.getStats()
      if (mine === statsGeneration) stats.value = response.data
    } catch (err: unknown) {
      if (mine === statsGeneration) error.value = apiError(err, 'Failed to load stats')
    }
  }

  async function loadActivity(limit = 20): Promise<void> {
    const mine = ++activityGeneration
    try {
      const response = await dashboardApi.getActivity(limit)
      if (mine === activityGeneration) activity.value = response.data
    } catch (err: unknown) {
      if (mine === activityGeneration) error.value = apiError(err, 'Failed to load activity')
    }
  }

  function clearError(): void {
    error.value = null
  }

  return {
    // State
    stats,
    activity,
    alerts,
    activityChart,
    leagueChart,
    loading,
    error,
    // Actions
    loadDashboard,
    loadStats,
    loadActivity,
    clearError,
  }
})
