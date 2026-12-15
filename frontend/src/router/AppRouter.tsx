import React, { useEffect } from 'react'
import { Routes, Route, Navigate, Outlet, useLocation } from 'react-router-dom'
import toast from 'react-hot-toast'
import { useAuthStore } from '../store/authStore'
import { getMe } from '../api/auth'
import Sidebar from '../components/Sidebar'
import Login from '../pages/Login'
import Register from '../pages/Register'
import Dashboard from '../pages/Dashboard'
import Requests from '../pages/Requests'
import RequestDetail from '../pages/RequestDetail'
import AgentChat from '../pages/AgentChat'
import AdminUsers from '../pages/AdminUsers'
import ImportData from '../pages/ImportData'
import StoreConnections from '../pages/StoreConnections'
import Contracts from '../pages/Contracts'
import ContractDetail from '../pages/ContractDetail'
import Suppliers from '../pages/Suppliers'
import SupplierDetail from '../pages/SupplierDetail'
import Settings from '../pages/Settings'

export const PrivateRoute: React.FC = () => {
  const { token, user, setUser, logout } = useAuthStore()
  const location = useLocation()

  useEffect(() => {
    if (token && !user) {
      getMe()
        .then((res) => setUser(res.data))
        .catch(() => logout())
    }
  }, [token, user, setUser, logout])

  if (!token) {
    return <Navigate to="/login" replace />
  }

  const isAgentPage = location.pathname.startsWith('/agent')

  return (
    <div className="min-h-screen bg-paper text-ink">
      <Sidebar />
      <div className="lg:pl-[248px] min-h-screen flex flex-col">
        {isAgentPage ? (
          <main className="flex-1 min-w-0">
            <Outlet />
          </main>
        ) : (
          <>
            <main className="flex-1 max-w-7xl w-full mx-auto px-6 lg:px-10 py-8">
              <Outlet />
            </main>
            <footer className="border-t border-rule bg-sunk/40 py-3.5 px-6 lg:px-10 font-mono text-[11px] text-ink-3">
              <div className="max-w-7xl mx-auto">
                Agent chỉ tạo phiếu NHÁP — mọi quyết định mua hàng do con người phê duyệt.
              </div>
            </footer>
          </>
        )}
      </div>
    </div>
  )
}

export const AdminRoute: React.FC = () => {
  const { user } = useAuthStore()

  useEffect(() => {
    if (user && user.role !== 'ADMIN') {
      toast.error('Không có quyền truy cập')
    }
  }, [user])

  if (user && user.role !== 'ADMIN') {
    return <Navigate to="/dashboard" replace />
  }

  return <Outlet />
}

export const SettingsRoute: React.FC = () => {
  const { user } = useAuthStore()

  useEffect(() => {
    if (user && user.role !== 'ADMIN' && user.role !== 'MANAGER') {
      toast.error('Không có quyền truy cập')
    }
  }, [user])

  if (user && user.role !== 'ADMIN' && user.role !== 'MANAGER') {
    return <Navigate to="/dashboard" replace />
  }

  return <Outlet />
}

export const AppRouter: React.FC = () => {
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route path="/" element={<PrivateRoute />}>
        <Route index element={<Navigate to="/dashboard" replace />} />
        <Route path="dashboard" element={<Dashboard />} />
        <Route path="requests" element={<Requests />} />
        <Route path="requests/:id" element={<RequestDetail />} />
        <Route path="contracts" element={<Contracts />} />
        <Route path="contracts/:id" element={<ContractDetail />} />
        <Route path="suppliers" element={<Suppliers />} />
        <Route path="suppliers/:id" element={<SupplierDetail />} />
        <Route path="agent" element={<AgentChat />} />
        <Route element={<SettingsRoute />}>
          <Route path="settings" element={<Settings />} />
        </Route>
        <Route element={<AdminRoute />}>
          <Route path="import" element={<ImportData />} />
          <Route path="stores" element={<StoreConnections />} />
          <Route path="admin/users" element={<AdminUsers />} />
        </Route>
      </Route>
      <Route path="*" element={<Navigate to="/dashboard" replace />} />
    </Routes>
  )
}

export default AppRouter
