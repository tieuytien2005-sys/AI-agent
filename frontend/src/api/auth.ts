import client from './client'
import type { User } from '../types'

export const login = (email: string, password: string) =>
  client.post<{ access_token: string; token_type: string; user?: User }>(
    '/auth/login',
    new URLSearchParams({ username: email, password }),
    { headers: { 'Content-Type': 'application/x-www-form-urlencoded' } }
  )

export const getMe = async () => {
  const res = await client.get<User>('/auth/me')
  return {
    ...res,
    data: {
      ...res.data,
      is_active: res.data.is_active ?? true,
    },
  }
}

export const register = (data: {
  email: string
  full_name: string
  password: string
  role: string
}) => client.post<User>('/auth/register', data)

export const getUsers = () => client.get<User[]>('/auth/users')
