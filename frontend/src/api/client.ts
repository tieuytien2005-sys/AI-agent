import axios from 'axios'
import { useAuthStore } from '../store/authStore'

const client = axios.create({
  baseURL: '/api',
})

client.interceptors.request.use((config) => {
  const token = useAuthStore.getState().token || localStorage.getItem('procurement_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

client.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error?.response?.status
    const reqUrl: string = error?.config?.url || ''
    // Không tự động redirect /login nếu đang ở màn hình login hoặc gọi /auth/register từ modal
    if (status === 401 && !reqUrl.includes('/auth/login') && !reqUrl.includes('/auth/register')) {
      useAuthStore.getState().logout()
    }
    return Promise.reject(error)
  }
)

export default client
