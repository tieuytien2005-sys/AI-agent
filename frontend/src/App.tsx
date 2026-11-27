import React from 'react'
import { BrowserRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Toaster } from 'react-hot-toast'
import AppRouter from './router/AppRouter'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      refetchOnWindowFocus: false,
    },
  },
})

export const App: React.FC = () => {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRouter />
        <Toaster
          position="top-right"
          toastOptions={{
            duration: 3800,
            style: {
              fontSize: '13px',
              fontFamily: '"IBM Plex Sans", sans-serif',
              fontWeight: 500,
              backgroundColor: 'rgb(251, 248, 241)',
              color: 'rgb(23, 32, 28)',
              border: '1px solid rgb(23, 32, 28)',
              borderRadius: '2px',
              boxShadow: '2px 2px 0 rgb(23, 32, 28)',
            },
            success: {
              iconTheme: {
                primary: 'rgb(40, 115, 76)',
                secondary: 'rgb(251, 248, 241)',
              },
            },
            error: {
              iconTheme: {
                primary: 'rgb(179, 38, 30)',
                secondary: 'rgb(251, 248, 241)',
              },
            },
          }}
        />
      </BrowserRouter>
    </QueryClientProvider>
  )
}

export default App
