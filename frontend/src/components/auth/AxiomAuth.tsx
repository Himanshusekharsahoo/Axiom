'use client'

import {
  useMemo,
  useState,
  type FormEvent,
  type MouseEvent,
  type ReactNode,
  type CSSProperties,
  type ComponentType,
  type SVGProps,
} from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { ArrowLeft, ArrowRight, Eye, EyeOff, Lock, Mail, ShieldCheck, Sparkles } from 'lucide-react'
import { AuthApiError, authApi } from '@/lib/api/auth'
import { useAuthStore } from '@/lib/auth-store'
import { getSafeRedirectPath } from '@/lib/safe-redirect';
import { AuthNotification } from '@/components/auth/AuthNotification'

function safeGoogleStartError(error: unknown): string {
  if (error instanceof AuthApiError) {
    if (error.status === 401) return 'Your session could not be verified. Refresh the page and try Google sign-in again.'
    if (error.status === 403) return 'Google sign-in could not be securely started. Refresh the page and try again.'
    if (error.status === 503 || (error.status !== undefined && error.status >= 500)) {
      return 'Google sign-in is temporarily unavailable. Please try again in a moment.'
    }
  }
  if (error instanceof TypeError) {
    return 'A network problem interrupted Google sign-in. Check your connection and try again.'
  }
  return 'Unable to start Google sign-in. Please try again.'
}

export type AuthMode = 'signin' | 'signup'
type Point = { x: number; y: number }
type IconComponent = ComponentType<SVGProps<SVGSVGElement>>

function InteractiveField({
  icon: Icon,
  children,
  className = '',
}: {
  icon: IconComponent
  children: ReactNode
  className?: string
}) {
  const [point, setPoint] = useState<Point | null>(null)
  const track = (event: MouseEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    setPoint({ x: event.clientX - rect.left, y: event.clientY - rect.top })
  }
  return (
    <div
      className={`auth-field ${className}`}
      onMouseMove={track}
      onMouseLeave={() => setPoint(null)}
      style={
        {
          '--field-x': `${point?.x ?? -999}px`,
          '--field-y': `${point?.y ?? -999}px`,
        } as CSSProperties
      }
    >
      <Icon className="auth-field-icon" aria-hidden="true" />
      {children}
    </div>
  )
}

function AxiomMark() {
  return (
    <div className="auth-mark group" aria-hidden="true">
      <svg className="auth-precision-ring" viewBox="0 0 40 40" fill="none">
        <circle cx="20" cy="20" r="17" stroke="currentColor" strokeWidth=".75" strokeDasharray="3 5" />
      </svg>
      <svg className="auth-monogram" viewBox="0 0 24 24" fill="none">
        <path d="M12 3.2 20.4 20h-3.75L12 10.55 7.35 20H3.6L12 3.2Z" fill="#F5F5F7" />
        <path d="M8.75 16.35h6.5" stroke="#F5F5F7" strokeWidth="1.65" strokeLinecap="square" />
      </svg>
    </div>
  )
}

const personalDomains = new Set([
  'gmail.com',
  'googlemail.com',
  'outlook.com',
  'outlook.co.uk',
  'hotmail.com',
  'hotmail.co.uk',
  'live.com',
  'live.co.uk',
  'icloud.com',
  'me.com',
  'mac.com',
  'proton.me',
  'protonmail.com',
])

function domainKind(email: string) {
  const normalized = email.trim().toLowerCase()
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalized)) return null
  const domain = normalized.slice(normalized.lastIndexOf('@') + 1)
  if (domain.endsWith('.edu') || domain.includes('.ac.')) return { label: 'Academic', kind: 'academic' }
  if (personalDomains.has(domain)) return { label: 'Personal', kind: 'personal' }
  return { label: 'Work', kind: 'work' }
}

function strength(password: string) {
  if (!password) return 0
  let score = 1
  if (password.length >= 8) score++
  if (password.length >= 12) score++
  const characterGroups = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((pattern) => pattern.test(password)).length
  if (characterGroups >= 3) score++
  return Math.min(score, 4)
}

function AuthPasswordField({
  id,
  label,
  value,
  onChange,
  autoComplete,
}: {
  id: string
  label: string
  value: string
  onChange: (value: string) => void
  autoComplete: string
}) {
  const [visible, setVisible] = useState(false)
  const [decrypting, setDecrypting] = useState(false)
  const [capsLock, setCapsLock] = useState(false)
  const reveal = () => {
    setDecrypting(true)
    setVisible((current) => !current)
    window.setTimeout(() => setDecrypting(false), 180)
  }
  return (
    <div className="auth-password-control">
      <label className="auth-label" htmlFor={id}>
        {label}
      </label>
      <InteractiveField icon={Lock} className="auth-password-field">
        <input
          className={decrypting ? 'auth-decrypting' : ''}
          id={id}
          name={id}
          type={visible ? 'text' : 'password'}
          autoComplete={autoComplete}
          placeholder={label === 'Confirm Password' ? 'Re-enter your password' : 'Enter your password'}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={(event) => setCapsLock(event.getModifierState('CapsLock'))}
          onKeyUp={(event) => setCapsLock(event.getModifierState('CapsLock'))}
          onBlur={() => setCapsLock(false)}
          required
        />
        {capsLock && (
          <span className="caps-warning" aria-live="polite">
            CAPS
          </span>
        )}
        {label === 'Password' && (
          <span
            className={`entropy entropy-${strength(value)}`}
            role="img"
            aria-label={`Password strength indicator, ${strength(value)} of 4`}
          >
            {[1, 2, 3, 4].map((bar) => (
              <i key={bar} className={strength(value) >= bar ? 'filled' : ''} />
            ))}
          </span>
        )}
        <button
          className="visibility-toggle"
          type="button"
          onClick={reveal}
          aria-label={`${visible ? 'Hide' : 'Show'} ${label.toLowerCase()}`}
        >
          {visible ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
        </button>
      </InteractiveField>
    </div>
  )
}

function GoogleMark() {
  return (
    <svg className="google-mark" viewBox="0 0 20 20" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M19.6 10.23c0-.68-.06-1.36-.18-2H10v3.79h5.38a4.6 4.6 0 0 1-2 3.02v2.46h3.23c1.9-1.75 2.99-4.33 2.99-7.27Z"
      />
      <path
        fill="#34A853"
        d="M10 20c2.7 0 4.97-.9 6.62-2.5l-3.23-2.46c-.9.6-2.05.96-3.39.96-2.6 0-4.8-1.76-5.59-4.13H1.08v2.54A10 10 0 0 0 10 20Z"
      />
      <path
        fill="#FBBC05"
        d="M4.41 11.87a6 6 0 0 1 0-3.74V5.59H1.08a10 10 0 0 0 0 8.82l3.33-2.54Z"
      />
      <path
        fill="#EA4335"
        d="M10 3.98c1.47 0 2.8.5 3.84 1.52l2.88-2.88C14.96.99 12.7 0 10 0a10 10 0 0 0-8.92 5.59l3.33 2.54C5.2 5.74 7.4 3.98 10 3.98Z"
      />
    </svg>
  )
}

export interface AxiomAuthProps {
  initialMode?: AuthMode
  returnTo?: string
  initialNotice?: string
  onSuccess?: () => void
}

export function AxiomAuth({
  initialMode = 'signin',
  returnTo = '/workspaces',
  initialNotice = '',
  onSuccess,
}: AxiomAuthProps) {
  const router = useRouter()
  const setSession = useAuthStore((state) => state.setSession)
  const safeReturnTo = getSafeRedirectPath(returnTo)

  const [authMode, setAuthMode] = useState<AuthMode>(initialMode)
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [authError, setAuthError] = useState('')
  const [infoMessage, setInfoMessage] = useState(initialNotice)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isGoogleLoading, setIsGoogleLoading] = useState(false)
  const [ssoNoticeOpen, setSsoNoticeOpen] = useState(false)
  const [ssoNoticeTrigger, setSsoNoticeTrigger] = useState(0)
  const [cardMouse, setCardMouse] = useState<Point>({ x: -999, y: -999 })

  const isBusy = isSubmitting || isGoogleLoading
  const detected = useMemo(() => domainKind(email), [email])
  const passwordsMatch = password.length > 0 && confirmPassword.length > 0 && password === confirmPassword
  const passwordMismatch = (password.length > 0 || confirmPassword.length > 0) && password !== confirmPassword

  const switchMode = (nextMode: AuthMode) => {
    setAuthMode(nextMode)
    setAuthError('')
    setInfoMessage('')
  }

  const handleGoogleAuth = async () => {
    if (isBusy) return
    setAuthError('')
    setInfoMessage('')
    setIsGoogleLoading(true)

    try {
      const { authorization_url } = await authApi.startGoogleAuth({
        mode: authMode,
        returnTo: safeReturnTo,
      })

      if (!authorization_url) {
        throw new Error('Unable to start Google authentication.')
      }

      window.location.assign(authorization_url)
    } catch (err) {
      setAuthError(safeGoogleStartError(err))
      setIsGoogleLoading(false)
    }
  }

  const handleCardMouseMove = (event: MouseEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect()
    setCardMouse({ x: event.clientX - rect.left, y: event.clientY - rect.top })
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setAuthError('')
    setInfoMessage('')

    const trimmedEmail = email.trim()
    if (!trimmedEmail || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmedEmail)) {
      setAuthError('Enter a valid email address to continue.')
      return
    }

    if (authMode === 'signup') {
      if (!password || password.length < 8) {
        setAuthError('Password must be at least 8 characters long.')
        return
      }
      if (!confirmPassword || password !== confirmPassword) {
        setAuthError('Passwords do not match. Please ensure both password fields are identical.')
        return
      }
    }

    if (authMode === 'signin' && !password) {
      setAuthError('Enter your password to continue.')
      return
    }

    setIsSubmitting(true)

    try {
      if (authMode === 'signup') {
        // 1. Dispatch real backend registration
        await authApi.register({
          email: trimmedEmail,
          password,
        })

        // 2. Immediate automatic login to establish real BFF session
        try {
          const session = await authApi.login({
            email: trimmedEmail,
            password,
          })

          if (
            !session ||
            !session.access_token ||
            typeof session.expires_in !== 'number' ||
            !session.user
          ) {
            throw new Error('Incomplete authentication response received from server')
          }

          setSession(session.access_token, session.expires_in, session.user)
          if (onSuccess) {
            onSuccess()
          } else {
            router.push(safeReturnTo)
          }
        } catch {
          // Registration succeeded, but auto-login encountered an issue
          setAuthMode('signin')
          setInfoMessage('Account created successfully. Please enter your password to sign in.')
        }
      } else {
        // Sign In Flow via BFF
        const session = await authApi.login({
          email: trimmedEmail,
          password,
        })

        // Strict contract validation before calling setSession()
        if (
          !session ||
          !session.access_token ||
          typeof session.expires_in !== 'number' ||
          !session.user
        ) {
          throw new Error('Incomplete authentication response received from server')
        }

        setSession(session.access_token, session.expires_in, session.user)
        if (onSuccess) {
          onSuccess()
        } else {
          router.push(safeReturnTo)
        }
      }
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : 'Authentication failed')
    } finally {
      setIsSubmitting(false)
    }
  }

  const title = authMode === 'signup' ? 'Create your AXIOM account' : 'Sign in to AXIOM'

  return (
    <main className="auth-page">
      <div className="auth-ambient auth-ambient-one" aria-hidden="true" />
      <div className="auth-ambient auth-ambient-two" aria-hidden="true" />
      <div className="auth-halo" aria-hidden="true" />
      <header className="auth-nav">
        <Link className="auth-back" href="/">
          <ArrowLeft size={15} />
          <span>Back</span>
        </Link>
        <button
          className="auth-create-link"
          type="button"
          onClick={() => switchMode(authMode === 'signup' ? 'signin' : 'signup')}
        >
          {authMode === 'signup' ? 'Sign In' : 'Create Account'}
          <ArrowRight size={13} />
        </button>
      </header>

      <section className="auth-stage" aria-label="AXIOM authentication">
        <div
          className="auth-card"
          onMouseMove={handleCardMouseMove}
          onMouseLeave={() => setCardMouse({ x: -999, y: -999 })}
        >
          <div className="auth-card-art" aria-hidden="true">
            <div className="auth-card-dots" />
            <div
              className="auth-card-cursor-dots"
              style={
                {
                  '--card-x': `${cardMouse.x}px`,
                  '--card-y': `${cardMouse.y}px`,
                } as CSSProperties
              }
            />
          </div>
          <div className="auth-card-content">
            <div className="auth-brand">
              <AxiomMark />
              <span>AXIOM</span>
            </div>
            <h1>{title}</h1>
            <p className="auth-subtitle">Access your personal research workspace</p>

            <form className="auth-form" onSubmit={handleSubmit} noValidate>
              <div className="auth-label-row">
                <label className="auth-label" htmlFor="auth-email">
                  Work or Personal Email
                </label>
                <div className="auth-quick">
                  <button type="button" onClick={() => setEmail('researcher@university.edu')}>
                    .edu
                  </button>
                  <span>·</span>
                  <button type="button" onClick={() => setEmail('you@gmail.com')}>
                    personal
                  </button>
                </div>
              </div>
              <InteractiveField icon={Mail}>
                <input
                  id="auth-email"
                  name="email"
                  autoComplete="email"
                  type="email"
                  placeholder="name@domain.com"
                  value={email}
                  onChange={(event) => {
                    setEmail(event.target.value)
                    setAuthError('')
                    setInfoMessage('')
                  }}
                  required
                />
                {detected && (
                  <span className={`domain-pill domain-${detected.kind}`}>
                    <i />
                    {detected.label}
                  </span>
                )}
              </InteractiveField>

              <AuthPasswordField
                id="auth-password"
                label="Password"
                autoComplete={authMode === 'signup' ? 'new-password' : 'current-password'}
                value={password}
                onChange={(value) => {
                  setPassword(value)
                  setAuthError('')
                  setInfoMessage('')
                }}
              />

              {authMode === 'signup' && (
                <>
                  <AuthPasswordField
                    id="confirm-password"
                    label="Confirm Password"
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(value) => {
                      setConfirmPassword(value)
                      setAuthError('')
                      setInfoMessage('')
                    }}
                  />
                  {(password || confirmPassword) && (
                    <p
                      className={`password-match ${
                        passwordsMatch ? 'password-match-success' : 'password-match-error'
                      }`}
                      role="status"
                    >
                      {passwordsMatch
                        ? '✓ Passwords match'
                        : passwordMismatch
                        ? "Passwords don't match"
                        : 'Enter your password again to confirm.'}
                    </p>
                  )}
                </>
              )}

              {authError && (
                <div className="auth-error" role="alert">
                  {authError}
                </div>
              )}

              {infoMessage && (
                <div className="auth-message" role="status">
                  {infoMessage}
                </div>
              )}

              <button className="auth-submit" type="submit" disabled={isBusy}>
                {isSubmitting ? (
                  <span className="auth-spinner" aria-label="Loading" />
                ) : (
                  <>
                    {authMode === 'signup' ? 'Create account' : 'Sign in'} <ArrowRight size={15} />
                  </>
                )}
              </button>

              <div className="auth-divider">
                <span />
                or continue with
                <span />
              </div>

              <div className="auth-alternatives">
                <button
                  type="button"
                  onClick={handleGoogleAuth}
                  disabled={isBusy}
                  aria-busy={isGoogleLoading}
                >
                  {isGoogleLoading ? (
                    <span className="auth-spinner" aria-label="Connecting to Google" />
                  ) : (
                    <>
                      <GoogleMark />
                      {authMode === 'signup' ? 'Sign up with Google' : 'Continue with Google'}
                    </>
                  )}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setSsoNoticeOpen(true)
                    setSsoNoticeTrigger((key) => key + 1)
                  }}
                >
                  <ShieldCheck className="auth-workspace-icon" aria-hidden="true" />
                  SSO / Workspace
                </button>
              </div>
            </form>
            <div className="auth-security">
              <div>
                <Lock size={12} />
                Secure access to your research workspace
              </div>
              <span>
                TLS 1.3 <i /> ZERO-KNOWLEDGE AUTH
              </span>
            </div>
          </div>
        </div>
        <div className="auth-page-caption">
          <span>RESEARCH, RECONSIDERED</span>
          <span>01 — SECURE ACCESS</span>
        </div>
      </section>
      <Sparkles className="auth-corner-sparkle" size={20} strokeWidth={1} aria-hidden="true" />
      <AuthNotification
        isOpen={ssoNoticeOpen}
        triggerKey={ssoNoticeTrigger}
        variant="error"
        title="SSO authentication unavailable"
        message="SSO / Workspace authentication is not currently supported. Please continue with Google or your email address."
        onDismiss={() => setSsoNoticeOpen(false)}
      />
    </main>
  )
}
