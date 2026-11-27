import { create } from 'zustand'

const TOKEN_KEY = 'procurement_token'
const USER_KEY = 'procurement_user'

export interface AuthState {
  token: string | null
  user: { id: number; email: string; full_name: string; role: string } | null
  setToken: (token: string) => void
  setUser: (user: AuthState['user']) => void
  logout: () => void
}

function loadInitialUser(): AuthState['user'] {
  try {
    const raw = localStorage.getItem(USER_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

export const useAuthStore = create<AuthState>((set) => ({
  token: localStorage.getItem(TOKEN_KEY),
  user: loadInitialUser(),
  setToken: (token: string) => {
    localStorage.setItem(TOKEN_KEY, token)
    set({ token })
  },
  setUser: (user: AuthState['user']) => {
    if (user) {
      localStorage.setItem(USER_KEY, JSON.stringify(user))
    } else {
      localStorage.removeItem(USER_KEY)
    }
    set({ user })
  },
  logout: () => {
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(USER_KEY)
    set({ token: null, user: null })
    if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
      window.location.href = '/login'
    }
  },
}))
