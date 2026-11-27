import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import './index.css'

document.documentElement.classList.add('fonts-pending')
const clearFontsPending = () => {
  document.documentElement.classList.remove('fonts-pending')
}
const fontTimeout = window.setTimeout(clearFontsPending, 1500)
if (typeof document !== 'undefined' && 'fonts' in document && document.fonts?.ready) {
  document.fonts.ready
    .then(() => {
      window.clearTimeout(fontTimeout)
      clearFontsPending()
    })
    .catch(() => {
      window.clearTimeout(fontTimeout)
      clearFontsPending()
    })
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
)
