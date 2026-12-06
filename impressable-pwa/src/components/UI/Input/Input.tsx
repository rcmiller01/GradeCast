import React, { InputHTMLAttributes, forwardRef } from 'react';
import './Input.css';

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string;
  hint?: string;
  leftIcon?: React.ReactNode;
  rightIcon?: React.ReactNode;
  leftAddon?: React.ReactNode;
  rightAddon?: React.ReactNode;
  fullWidth?: boolean;
}

const Input = forwardRef<HTMLInputElement, InputProps>(
  (
    {
      label,
      error,
      hint,
      leftIcon,
      rightIcon,
      leftAddon,
      rightAddon,
      fullWidth = false,
      className = '',
      id,
      ...props
    },
    ref
  ) => {
    const inputId = id || `input-${Math.random().toString(36).substr(2, 9)}`;
    const hasError = Boolean(error);

    const wrapperClassNames = [
      'input-wrapper',
      fullWidth ? 'input-full' : '',
      className,
    ]
      .filter(Boolean)
      .join(' ');

    const inputContainerClassNames = [
      'input-container',
      hasError ? 'input-error' : '',
      leftIcon ? 'input-has-left-icon' : '',
      rightIcon ? 'input-has-right-icon' : '',
      leftAddon ? 'input-has-left-addon' : '',
      rightAddon ? 'input-has-right-addon' : '',
    ]
      .filter(Boolean)
      .join(' ');

    return (
      <div className={wrapperClassNames}>
        {label && (
          <label htmlFor={inputId} className="input-label">
            {label}
          </label>
        )}
        <div className={inputContainerClassNames}>
          {leftAddon && <div className="input-addon input-addon-left">{leftAddon}</div>}
          {leftIcon && <span className="input-icon input-icon-left">{leftIcon}</span>}
          <input
            ref={ref}
            id={inputId}
            className="input-field"
            aria-invalid={hasError}
            aria-describedby={error ? `${inputId}-error` : hint ? `${inputId}-hint` : undefined}
            {...props}
          />
          {rightIcon && <span className="input-icon input-icon-right">{rightIcon}</span>}
          {rightAddon && <div className="input-addon input-addon-right">{rightAddon}</div>}
        </div>
        {error && (
          <span id={`${inputId}-error`} className="input-message input-message-error" role="alert">
            {error}
          </span>
        )}
        {hint && !error && (
          <span id={`${inputId}-hint`} className="input-message input-message-hint">
            {hint}
          </span>
        )}
      </div>
    );
  }
);

Input.displayName = 'Input';

export default Input;
