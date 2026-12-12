'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, Info, X } from 'lucide-react'

export const AUTH_NOTIFICATION_DURATION_MS = 4800
export const AUTH_NOTIFICATION_EXIT_MS = 160

export interface AuthNotificationProps {
  isOpen: boolean
  triggerKey: number
  title?: string
  message: string
  onDismiss: () => void
  durationMs?: number
  variant?: 'info' | 'error'
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false
  }
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

export function AuthNotification({
  isOpen,
  triggerKey,
  title,
  message,
  onDismiss,
  durationMs = AUTH_NOTIFICATION_DURATION_MS,
  variant = 'info',
}: AuthNotificationProps) {
  const [mounted, setMounted] = useState(false)
  const [isClosing, setIsClosing] = useState(false)
  const autoTimerRef = useRef<number | null>(null)
  const exitTimerRef = useRef<number | null>(null)
  const onDismissRef = useRef(onDismiss)
  onDismissRef.current = onDismiss

  const clearTimers = useCallback(() => {
    if (autoTimerRef.current !== null) {
      window.clearTimeout(autoTimerRef.current)
      autoTimerRef.current = null
    }
    if (exitTimerRef.current !== null) {
      window.clearTimeout(exitTimerRef.current)
      exitTimerRef.current = null
    }
  }, [])

  const startDismiss = useCallback(() => {
    clearTimers()

    if (prefersReducedMotion()) {
      setMounted(false)
      setIsClosing(false)
      onDismissRef.current()
      return
    }

    setIsClosing(true)
    exitTimerRef.current = window.setTimeout(() => {
      exitTimerRef.current = null
      setMounted(false)
      setIsClosing(false)
      onDismissRef.current()
    }, AUTH_NOTIFICATION_EXIT_MS)
  }, [clearTimers])

  useEffect(() => {
    if (!isOpen) {
      clearTimers()
      setMounted(false)
      setIsClosing(false)
      return
    }

    clearTimers()
    setMounted(true)
    setIsClosing(false)

    autoTimerRef.current = window.setTimeout(() => {
      autoTimerRef.current = null
      startDismiss()
    }, durationMs)
  }, [isOpen, triggerKey, durationMs, clearTimers, startDismiss])

  useEffect(() => {
    if (!mounted || isClosing) return

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        startDismiss()
      }
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [mounted, isClosing, startDismiss])

  useEffect(() => clearTimers, [clearTimers])

  return (
    <div
      className="auth-toast-viewport"
      aria-live={variant === 'error' ? 'assertive' : 'polite'}
      aria-atomic="true"
    >
      {mounted && (
        <div
          className="auth-toast"
          role={variant === 'error' ? 'alert' : 'status'}
          data-state={isClosing ? 'closing' : 'open'}
          data-variant={variant}
        >
          <span className="auth-toast-icon" aria-hidden="true">
            {variant === 'error' ? <AlertCircle size={15} strokeWidth={2} /> : <Info size={14} strokeWidth={2} />}
          </span>
          <div className="auth-toast-copy">
            {title && <strong className="auth-toast-title">{title}</strong>}
            <p className="auth-toast-text">{message}</p>
          </div>
          <button
            type="button"
            className="auth-toast-close"
            onClick={startDismiss}
            aria-label="Dismiss notification"
          >
            <X size={14} strokeWidth={2} aria-hidden="true" />
          </button>
        </div>
      )}
    </div>
  )
}
