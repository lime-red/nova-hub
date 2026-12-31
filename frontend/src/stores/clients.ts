import { defineStore } from 'pinia'
import { ref } from 'vue'
import { clientsApi, apiError } from '@/services/api'

export interface Client {
  id: number
  bbs_name: string
  client_id: string
  city?: string
  state?: string
  country?: string
  is_active: boolean
  last_seen?: string
  packets_sent_24h: number
  packets_received_24h: number
  // Each league whose League Status is not OK
  league_issues: string[]
}

export interface ClientDetail {
  id: number
  bbs_name: string
  client_id: string
  city?: string
  state?: string
  country?: string
  is_active: boolean
  created_at?: string
  stats: {
    last_seen?: string
    total_sent: number
    sent_24h: number
    total_received: number
    received_24h: number
  }
  packets: PacketHistoryItem[]
  league_memberships: LeagueMembershipInfo[]
  ftn_addresses: FtnAddressInfo[]
  owners?: OwnerInfo[]
  // Onboarding's Verify step
  stage?: 'approved' | 'claimed' | 'first_token' | 'first_upload' | 'active'
  first_token_at?: string | null
  first_upload_at?: string | null
  claim_waiting?: boolean // a claim link bound to the viewer is waiting
  old_secret_until?: string | null // a rotation kept the replaced secret working until then
}

// An FTN address this BBS holds, and the leagues whose membership uses it.
// A sysop who runs this BBS. email is only filled in for admins.
export interface OwnerInfo {
  user_id: number
  username: string
  full_name?: string | null
  email?: string | null
}

export interface FtnAddressInfo {
  id: number
  address: string
  leagues: string[]
}

export interface PacketHistoryItem {
  filename: string
  direction: string
  league_name: string
  source: string
  dest: string
  timestamp: string
  processed_at?: string
  retrieved_at?: string
  processing_run_id?: number
}

export interface LeagueMembershipInfo {
  league_id: number
  league_name: string
  full_id: string
  bbs_index: number
  fidonet_address?: string
  nodelist_filename?: string | null  // null until the league has a nodelist
}

export interface ClientCreated {
  id: number
  bbs_name: string
  client_id: string
  client_secret: string
}

export const useClientsStore = defineStore('clients', () => {
  // State
  const clients = ref<Client[]>([])
  const currentClient = ref<ClientDetail | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)

  // Actions
  // Only the newest call may fill the store: since #369 the hub answers
  // these reads in parallel, so an older, slower answer can land last (#397).
  let loadClientsGeneration = 0

  async function loadClients(): Promise<void> {
    const mine = ++loadClientsGeneration
    loading.value = true
    error.value = null

    try {
      const response = await clientsApi.list()
      if (mine === loadClientsGeneration) clients.value = response.data
    } catch (err: unknown) {
      if (mine === loadClientsGeneration) error.value = apiError(err, 'Failed to load clients')
    } finally {
      if (mine === loadClientsGeneration) loading.value = false
    }
  }

  // The id last asked for. A page shows nothing rather than another one's
  // data while its own loads, and a slow answer for an id since left behind
  // is dropped rather than shown under the new one's URL (#124).
  let currentClientWanted: number | null = null

  async function loadClient(id: number): Promise<void> {
    currentClientWanted = id
    if (currentClient.value?.id !== id) currentClient.value = null
    loading.value = true
    error.value = null

    try {
      const response = await clientsApi.get(id)
      if (currentClientWanted === id) currentClient.value = response.data
    } catch (err: unknown) {
      if (currentClientWanted === id) error.value = apiError(err, 'Failed to load client')
    } finally {
      if (currentClientWanted === id) loading.value = false
    }
  }

  async function createClient(bbsName: string, clientId: string): Promise<ClientCreated | null> {
    loading.value = true
    error.value = null

    try {
      const response = await clientsApi.create({ bbs_name: bbsName, client_id: clientId })
      await loadClients()
      return response.data
    } catch (err: unknown) {
      error.value = apiError(err, 'Failed to create client')
      return null
    } finally {
      loading.value = false
    }
  }

  async function updateClient(id: number, data: {
    bbs_name?: string
    city?: string
    state?: string
    country?: string
    is_active?: boolean
  }): Promise<boolean> {
    loading.value = true
    error.value = null

    try {
      await clientsApi.update(id, data)
      await loadClients()
      if (currentClient.value?.id === id) {
        await loadClient(id)
      }
      return true
    } catch (err: unknown) {
      error.value = apiError(err, 'Failed to update client')
      return false
    } finally {
      loading.value = false
    }
  }

  async function deleteClient(id: number): Promise<boolean> {
    loading.value = true
    error.value = null

    try {
      await clientsApi.delete(id)
      await loadClients()
      return true
    } catch (err: unknown) {
      error.value = apiError(err, 'Failed to delete client')
      return false
    } finally {
      loading.value = false
    }
  }

  async function regenerateSecret(
    id: number,
    overlapHours: number,
  ): Promise<{ client_secret: string; old_secret_until: string | null } | null> {
    loading.value = true
    error.value = null

    try {
      const response = await clientsApi.regenerateSecret(id, overlapHours)
      return response.data
    } catch (err: unknown) {
      error.value = apiError(err, 'Failed to regenerate secret')
      return null
    } finally {
      loading.value = false
    }
  }

  // FTN addresses (admin only). Each reloads the client so the list and its
  // league usage stay as the server sees them.
  async function changeFtnAddress(
    id: number,
    call: () => Promise<unknown>,
    failure: string
  ): Promise<boolean> {
    error.value = null
    try {
      await call()
      await loadClient(id)
      return true
    } catch (err: unknown) {
      error.value = apiError(err, failure)
      return false
    }
  }

  function addFtnAddress(id: number, address: string): Promise<boolean> {
    return changeFtnAddress(id, () => clientsApi.addFtnAddress(id, address), 'Failed to assign address')
  }

  function updateFtnAddress(id: number, addressId: number, address: string): Promise<boolean> {
    return changeFtnAddress(
      id, () => clientsApi.updateFtnAddress(id, addressId, address), 'Failed to change address'
    )
  }

  function deleteFtnAddress(id: number, addressId: number): Promise<boolean> {
    return changeFtnAddress(id, () => clientsApi.deleteFtnAddress(id, addressId), 'Failed to remove address')
  }

  function clearError(): void {
    error.value = null
  }

  function clearCurrentClient(): void {
    currentClient.value = null
  }

  return {
    // State
    clients,
    currentClient,
    loading,
    error,
    // Actions
    loadClients,
    loadClient,
    createClient,
    updateClient,
    deleteClient,
    regenerateSecret,
    addFtnAddress,
    updateFtnAddress,
    deleteFtnAddress,
    clearError,
    clearCurrentClient
  }
})
