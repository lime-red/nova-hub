<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useUsersStore, type User } from '@/stores/users'
import { useAuthStore } from '@/stores/auth'
import { usersApi } from '@/services/api'
import { useCopy } from '@/clipboard'
import AppLayout from '@/components/AppLayout.vue'

const usersStore = useUsersStore()
const authStore = useAuthStore()
const { copy, label: copyLabel } = useCopy()

// Re-link links: connect a sign-in to an existing account (the admin's own,
// one made here, or a sysop who lost their email). Shown once, like a claim link.
const relinkFor = ref<User | null>(null)
const relinkLink = ref<{ url: string; expires_at: string; superseded: number } | null>(null)
const actionError = ref<string | null>(null)
const unlinking = ref<User | null>(null)

async function issueRelink(user: User) {
  actionError.value = null
  try {
    relinkLink.value = (await usersApi.issueRelinkLink(user.id)).data
    relinkFor.value = user
  } catch (e: any) {
    actionError.value = e.response?.data?.detail || 'Could not issue the link.'
  }
}

async function handleUnlink() {
  if (!unlinking.value) return
  actionError.value = null
  try {
    await usersApi.unlink(unlinking.value.id)
    await usersStore.loadUsers()
  } catch (e: any) {
    actionError.value = e.response?.data?.detail || 'Could not remove the sign-in.'
  } finally {
    unlinking.value = null
  }
}

const showCreateModal = ref(false)
const showEditModal = ref(false)
const showDeleteModal = ref(false)

const editingUser = ref<User | null>(null)

// Create form
const newUsername = ref('')
const newPassword = ref('')
const newIsAdmin = ref(false)

// Edit form
const editUsername = ref('')
const editPassword = ref('')
const editIsAdmin = ref(false)
const editIsActive = ref(true)

onMounted(async () => {
  await usersStore.loadUsers()
})

function openCreateModal() {
  newUsername.value = ''
  newPassword.value = ''
  newIsAdmin.value = false
  usersStore.clearError()
  showCreateModal.value = true
}

function openEditModal(user: User) {
  editingUser.value = user
  editUsername.value = user.username
  editPassword.value = ''
  editIsAdmin.value = user.is_admin
  editIsActive.value = user.is_active !== false
  usersStore.clearError()
  showEditModal.value = true
}

function openDeleteModal(user: User) {
  editingUser.value = user
  showDeleteModal.value = true
}

async function handleCreate() {
  if (!newUsername.value || !newPassword.value) return

  const success = await usersStore.createUser({
    username: newUsername.value,
    password: newPassword.value,
    is_admin: newIsAdmin.value
  })

  if (success) {
    showCreateModal.value = false
  }
}

async function handleEdit() {
  if (!editingUser.value || !editUsername.value) return

  const data: { username?: string; password?: string; is_admin?: boolean; is_active?: boolean } = {}

  if (editUsername.value !== editingUser.value.username) {
    data.username = editUsername.value
  }

  if (editPassword.value) {
    data.password = editPassword.value
  }

  if (editIsAdmin.value !== editingUser.value.is_admin) {
    data.is_admin = editIsAdmin.value
  }

  if (editIsActive.value !== (editingUser.value.is_active !== false)) {
    data.is_active = editIsActive.value
  }

  // Only update if there are changes
  if (Object.keys(data).length === 0) {
    showEditModal.value = false
    return
  }

  const success = await usersStore.updateUser(editingUser.value.id, data)

  if (success) {
    showEditModal.value = false
    editingUser.value = null
  }
}

async function handleDelete() {
  if (!editingUser.value) return

  const success = await usersStore.deleteUser(editingUser.value.id)

  if (success) {
    showDeleteModal.value = false
    editingUser.value = null
  }
}

function canDelete(user: User): boolean {
  // Can't delete yourself
  return user.id !== authStore.user?.id
}
</script>

<template>
  <AppLayout>
    <div class="page">
      <header class="page-header">
        <div>
          <h1>User Management</h1>
          <p class="text-muted">
            Sysops create their own account by signing in. Make one the owner of a BBS on its page.
          </p>
        </div>
        <button class="btn btn-primary" @click="openCreateModal">
          Add User
        </button>
      </header>

      <div v-if="actionError" class="alert alert-error mb-4">{{ actionError }}</div>

      <!-- Loading -->
      <div v-if="usersStore.loading && usersStore.users.length === 0" class="loading-state">
        <div class="spinner"></div>
        <p>Loading users...</p>
      </div>

      <!-- Error -->
      <div v-else-if="usersStore.error && usersStore.users.length === 0" class="alert alert-error">
        {{ usersStore.error }}
        <button class="btn btn-sm btn-secondary mt-2" @click="usersStore.loadUsers">Retry</button>
      </div>

      <!-- Users Table -->
      <div v-else class="card">
        <div class="card-body" style="padding: 0;">
          <table class="table">
            <thead>
              <tr>
                <th>User</th>
                <th>Role</th>
                <th>Signs in with</th>
                <th>Owns</th>
                <th>Last sign-in</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="usersStore.users.length === 0">
                <td colspan="6" class="text-center text-muted" style="padding: 2rem;">
                  No users found
                </td>
              </tr>
              <tr
                v-for="user in usersStore.users"
                :key="user.id"
                :class="{ 'row-current': user.id === authStore.user?.id }"
              >
                <td>
                  <span class="username">{{ user.username }}</span>
                  <span v-if="user.id === authStore.user?.id" class="badge badge-info ml-2">You</span>
                  <div v-if="user.full_name || user.email" class="text-muted small">
                    {{ [user.full_name, user.email].filter(Boolean).join(' · ') }}
                  </div>
                </td>
                <td>
                  <span class="badge" :class="user.is_admin ? 'badge-warning' : 'badge-secondary'">
                    {{ user.is_admin ? 'Admin' : 'Sysop' }}
                  </span>
                  <span v-if="user.is_active === false" class="badge badge-danger ml-2">Disabled</span>
                </td>
                <td>
                  <span v-if="user.sso_linked" class="badge badge-info">Provider</span>
                  <span v-if="user.has_password" class="badge badge-secondary ml-2">Password</span>
                  <span v-if="!user.sso_linked && !user.has_password" class="text-muted">Nothing</span>
                </td>
                <td>
                  <template v-if="user.owned_clients?.length">
                    <router-link
                      v-for="(c, i) in user.owned_clients"
                      :key="c.id"
                      :to="`/clients/${c.id}`"
                    >{{ c.bbs_name }}{{ i < user.owned_clients.length - 1 ? ', ' : '' }}</router-link>
                  </template>
                  <span v-else class="text-muted">-</span>
                </td>
                <td class="text-muted">{{ user.last_login || 'Never' }}</td>
                <td class="actions">
                  <button class="btn btn-sm btn-secondary" @click="openEditModal(user)">
                    Edit
                  </button>
                  <button
                    class="btn btn-sm btn-secondary"
                    title="A single-use link: whoever signs in through it gets this account"
                    @click="issueRelink(user)"
                  >
                    {{ user.sso_linked ? 'Replace sign-in' : 'Connect sign-in' }}
                  </button>
                  <button
                    v-if="user.sso_linked && (user.id !== authStore.user?.id || user.has_password)"
                    class="btn btn-sm btn-secondary"
                    @click="unlinking = user"
                  >
                    Remove sign-in
                  </button>
                  <button
                    v-if="canDelete(user)"
                    class="btn btn-sm btn-danger"
                    @click="openDeleteModal(user)"
                  >
                    Delete
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Create Modal -->
      <div v-if="showCreateModal" class="modal-overlay" @click.self="showCreateModal = false">
        <div class="modal">
          <div class="modal-header">
            <h3>Add New User</h3>
            <button class="modal-close" @click="showCreateModal = false">&times;</button>
          </div>
          <form @submit.prevent="handleCreate">
            <div class="modal-body">
              <p class="text-muted mb-4">
                An account made here signs in with a password. Sysops don't need one: signing in
                creates their account.
              </p>
              <div v-if="usersStore.error" class="alert alert-error mb-4">
                {{ usersStore.error }}
              </div>
              <div class="form-group">
                <label for="newUsername">Username</label>
                <input
                  id="newUsername"
                  v-model="newUsername"
                  type="text"
                  placeholder="Enter username"
                  required
                />
              </div>
              <div class="form-group">
                <label for="newPassword">Password</label>
                <input
                  id="newPassword"
                  v-model="newPassword"
                  type="password"
                  placeholder="Enter password"
                  required
                />
                <small class="text-muted">
                  Long beats complex: a few words make a good one. Capitals,
                  digits and symbols aren't required.
                </small>
              </div>
              <div class="form-group">
                <label class="checkbox-label">
                  <input type="checkbox" v-model="newIsAdmin" />
                  <span>Admin privileges</span>
                </label>
                <small class="text-muted">Admins can manage users, clients, and leagues</small>
              </div>
            </div>
            <div class="modal-footer">
              <button type="button" class="btn btn-secondary" @click="showCreateModal = false">
                Cancel
              </button>
              <button
                type="submit"
                class="btn btn-primary"
                :disabled="usersStore.loading || !newUsername || !newPassword"
              >
                Create User
              </button>
            </div>
          </form>
        </div>
      </div>

      <!-- Edit Modal -->
      <div v-if="showEditModal" class="modal-overlay" @click.self="showEditModal = false">
        <div class="modal">
          <div class="modal-header">
            <h3>Edit User</h3>
            <button class="modal-close" @click="showEditModal = false">&times;</button>
          </div>
          <form @submit.prevent="handleEdit">
            <div class="modal-body">
              <div v-if="usersStore.error" class="alert alert-error mb-4">
                {{ usersStore.error }}
              </div>
              <div class="form-group">
                <label for="editUsername">Username</label>
                <input
                  id="editUsername"
                  v-model="editUsername"
                  type="text"
                  placeholder="Enter username"
                  required
                />
              </div>
              <div class="form-group">
                <label for="editPassword">New Password</label>
                <input
                  id="editPassword"
                  v-model="editPassword"
                  type="password"
                  placeholder="Leave blank to keep current"
                />
                <small class="text-muted">Leave blank to keep current password</small>
              </div>
              <div class="form-group">
                <label class="checkbox-label">
                  <input
                    type="checkbox"
                    v-model="editIsAdmin"
                    :disabled="editingUser?.id === authStore.user?.id"
                  />
                  <span>Admin privileges</span>
                </label>
                <small v-if="editingUser?.id === authStore.user?.id" class="text-muted">
                  You cannot change your own admin status
                </small>
              </div>
              <div class="form-group">
                <label class="checkbox-label">
                  <input
                    type="checkbox"
                    v-model="editIsActive"
                    :disabled="editingUser?.id === authStore.user?.id"
                  />
                  <span>Account enabled</span>
                </label>
                <small class="text-muted">
                  A disabled account can't sign in, and its session stops working. Nothing is deleted.
                </small>
              </div>
            </div>
            <div class="modal-footer">
              <button type="button" class="btn btn-secondary" @click="showEditModal = false">
                Cancel
              </button>
              <button
                type="submit"
                class="btn btn-primary"
                :disabled="usersStore.loading || !editUsername"
              >
                Save Changes
              </button>
            </div>
          </form>
        </div>
      </div>

      <!-- Re-link link, shown once -->
      <div v-if="relinkLink" class="modal-overlay">
        <div class="modal">
          <div class="modal-header">
            <h3>Sign-in link for {{ relinkFor?.username }}</h3>
          </div>
          <div class="modal-body">
            <p class="mb-4">
              Send this to the person who should sign in as <strong>{{ relinkFor?.username }}</strong>.
              Whoever opens it and signs in gets this account<template v-if="relinkFor?.sso_linked">,
              replacing the sign-in it has now</template>. It works once, until
              {{ new Date(relinkLink.expires_at).toLocaleString() }}.
            </p>
            <div v-if="relinkLink.superseded" class="alert alert-warning mb-4">
              The previous unused link for this account no longer works.
            </div>
            <div class="secret-display">
              <input type="text" :value="relinkLink.url" readonly class="font-mono" />
              <button type="button" class="btn btn-secondary" @click="copy('relink', relinkLink.url, $event)">
                {{ copyLabel('relink') }}
              </button>
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-primary" @click="relinkLink = null">Done</button>
          </div>
        </div>
      </div>

      <!-- Remove sign-in -->
      <div v-if="unlinking" class="modal-overlay" @click.self="unlinking = null">
        <div class="modal">
          <div class="modal-header">
            <h3>Remove sign-in</h3>
          </div>
          <div class="modal-body">
            <p>
              <strong>{{ unlinking.username }}</strong> will no longer be able to sign in through the
              provider<template v-if="unlinking.has_password">, only with their password</template>.
              A sign-in link connects a new one.
            </p>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-secondary" @click="unlinking = null">Cancel</button>
            <button type="button" class="btn btn-danger" @click="handleUnlink">Remove sign-in</button>
          </div>
        </div>
      </div>

      <!-- Delete Modal -->
      <div v-if="showDeleteModal" class="modal-overlay" @click.self="showDeleteModal = false">
        <div class="modal">
          <div class="modal-header">
            <h3>Delete User</h3>
            <button class="modal-close" @click="showDeleteModal = false">&times;</button>
          </div>
          <div class="modal-body">
            <p>Are you sure you want to delete <strong>{{ editingUser?.username }}</strong>?</p>
            <p class="text-muted mt-2">This action cannot be undone.</p>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-secondary" @click="showDeleteModal = false">
              Cancel
            </button>
            <button
              type="button"
              class="btn btn-danger"
              @click="handleDelete"
              :disabled="usersStore.loading"
            >
              Delete User
            </button>
          </div>
        </div>
      </div>
    </div>
  </AppLayout>
</template>

<style scoped>
.page {
  max-width: 1200px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 1.5rem;
}

.page-header h1 {
  margin-bottom: 0.25rem;
}

.loading-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 4rem;
  gap: 1rem;
}

.username {
  font-weight: 500;
}

.row-current {
  background: rgba(59, 130, 246, 0.05);
}

.ml-2 {
  margin-left: 0.5rem;
}

.badge-warning {
  background: rgba(245, 158, 11, 0.1);
  color: #d97706;
}

.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  justify-content: flex-end;
}

.small {
  font-size: 0.8125rem;
}

.secret-display {
  display: flex;
  gap: 0.5rem;
}

.secret-display input {
  flex: 1;
}

.form-group {
  margin-bottom: 1rem;
}

.form-group label {
  display: block;
  font-weight: 500;
  margin-bottom: 0.375rem;
}

.form-group small {
  display: block;
  margin-top: 0.25rem;
}

.checkbox-label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  cursor: pointer;
}

.checkbox-label input[type="checkbox"] {
  width: auto;
}

/* Modal styles */
.modal-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background-color: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}

.modal {
  background: var(--color-surface);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  width: 100%;
  max-width: 480px;
}

.modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1rem 1.5rem;
  border-bottom: 1px solid var(--color-border);
}

.modal-header h3 {
  margin: 0;
}

.modal-close {
  background: none;
  border: none;
  font-size: 1.5rem;
  cursor: pointer;
  color: var(--color-text-muted);
  line-height: 1;
}

.modal-close:hover {
  color: var(--color-text);
}

.modal-body {
  padding: 1.5rem;
}

.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 0.75rem;
  padding: 1rem 1.5rem;
  border-top: 1px solid var(--color-border);
}

.mb-4 {
  margin-bottom: 1rem;
}

.mt-2 {
  margin-top: 0.5rem;
}
</style>
