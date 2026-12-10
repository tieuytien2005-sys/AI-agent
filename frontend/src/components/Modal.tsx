import React, { useEffect, useRef } from 'react'
import { X } from 'lucide-react'

interface ModalProps {
  isOpen: boolean
  onClose: () => void
  title: string
  children: React.ReactNode
  maxWidthClass?: string
}

export const Modal: React.FC<ModalProps> = ({
  isOpen,
  onClose,
  title,
  children,
  maxWidthClass = 'max-w-lg',
}) => {
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const onCloseRef = useRef(onClose)
  onCloseRef.current = onClose

  useEffect(() => {
    if (!isOpen) return
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCloseRef.current()
    }
    window.addEventListener('keydown', handleKeyDown)

    const timer = window.setTimeout(() => {
      const container = bodyRef.current
      if (!container) return
      // Ưu tiên focus vào ô nhập trong thân modal, không bao giờ nhảy lên nút X tiêu đề
      const firstField = container.querySelector<HTMLElement>(
        'textarea:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled])'
      )
      if (firstField) {
        firstField.focus()
        return
      }
      const firstBtn = container.querySelector<HTMLElement>('button:not([disabled])')
      firstBtn?.focus()
    }, 30)

    return () => {
      document.body.style.overflow = prevOverflow
      window.removeEventListener('keydown', handleKeyDown)
      window.clearTimeout(timer)
    }
  }, [isOpen])

  if (!isOpen) return null

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-4 bg-ink/60 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="modal-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) onCloseRef.current()
      }}
    >
      <div
        className={`relative w-full ${maxWidthClass} bg-card border-2 border-ink rounded-sm shadow-stamp overflow-hidden`}
      >
        <div className="flex items-center justify-between gap-3 px-4 sm:px-5 py-3.5 border-b border-rule bg-sunk/80">
          <h3 id="modal-title" className="font-display text-base sm:text-lg font-semibold text-ink">
            {title}
          </h3>
          <button
            type="button"
            onClick={() => onCloseRef.current()}
            className="p-1 text-ink-2 hover:text-ink hover:bg-paper rounded-sm border border-transparent hover:border-rule"
            aria-label="Đóng hộp thoại"
          >
            <X className="w-4 h-4" />
          </button>
        </div>
        <div ref={bodyRef} className="p-4 sm:p-5 max-h-[82vh] overflow-y-auto">
          {children}
        </div>
      </div>
    </div>
  )
}

export default Modal
