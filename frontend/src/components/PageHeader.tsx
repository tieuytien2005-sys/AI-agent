import React from 'react'

export interface PageHeaderProps {
  eyebrow?: string
  title: React.ReactNode
  description?: React.ReactNode
  actions?: React.ReactNode
  children?: React.ReactNode
}

export const PageHeader: React.FC<PageHeaderProps> = ({
  eyebrow,
  title,
  description,
  actions,
  children,
}) => {
  return (
    <header className="pb-4 mb-6 border-b-4 border-double border-rule">
      <div className="flex flex-col sm:flex-row sm:items-end sm:justify-between gap-4">
        <div className="space-y-1 min-w-0">
          {eyebrow && <div className="eyebrow">{eyebrow}</div>}
          <h1 className="font-display text-2xl sm:text-3xl font-semibold text-ink tracking-tight leading-tight">
            {title}
          </h1>
          {description && (
            <p className="text-sm text-ink-2 max-w-2xl leading-relaxed">{description}</p>
          )}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2.5 shrink-0">{actions}</div>}
      </div>
      {children && <div className="mt-4">{children}</div>}
    </header>
  )
}

export default PageHeader
