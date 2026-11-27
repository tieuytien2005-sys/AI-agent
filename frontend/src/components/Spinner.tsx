import React from 'react'

interface SpinnerProps {
  size?: 'sm' | 'md' | 'lg'
  className?: string
}

const SIZE_CLASSES: Record<NonNullable<SpinnerProps['size']>, string> = {
  sm: 'w-4 h-4 border-2',
  md: 'w-6 h-6 border-2',
  lg: 'w-8 h-8 border-[3px]',
}

export const Spinner: React.FC<SpinnerProps> = ({ size = 'md', className = '' }) => {
  return (
    <span
      role="status"
      aria-label="Đang xử lý"
      className={`inline-block rounded-full border-rule border-t-brand animate-spin ${SIZE_CLASSES[size]} ${className}`}
    />
  )
}

export default Spinner
