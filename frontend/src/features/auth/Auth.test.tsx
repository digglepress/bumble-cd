// @vitest-environment jsdom
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';

import { renderPage } from '@/test/render';

it('keeps a blank username on the first sign-in step', async () => {
  const user = userEvent.setup();
  renderPage('/login/', { screen: 'login' });
  await user.click(screen.getByRole('button', { name: 'Continue' }));
  expect(screen.getByRole('alert')).toHaveTextContent('Enter your username.');
});

it('allows a user to return to the username step', async () => {
  const user = userEvent.setup();
  renderPage('/login/', { screen: 'login' });
  await user.type(screen.getByRole('textbox', { name: /Username/ }), 'tester');
  await user.click(screen.getByRole('button', { name: 'Continue' }));
  await user.click(screen.getByRole('button', { name: 'Change' }));
  expect(screen.getByRole('textbox', { name: /Username/ })).toHaveValue('tester');
});

it('requests the setup token only when required', () => {
  renderPage('/setup/', { screen: 'setup', setup: { tokenRequired: true, email: '', username: 'admin', errors: {} } });
  expect(screen.getByLabelText(/Setup token/)).toBeRequired();
});

it('prevents creating an owner when the passwords differ', async () => {
  const user = userEvent.setup();
  renderPage('/setup/', { screen: 'setup', setup: { tokenRequired: false, email: '', username: 'admin', errors: {} } });
  await user.type(screen.getByLabelText(/^Password/), 'a-strong-pass');
  await user.type(screen.getByLabelText(/^Confirm password/), 'a-different-pass');
  await user.click(screen.getByRole('button', { name: 'Create administrator' }));
  expect(screen.getByRole('alert')).toHaveTextContent('Passwords do not match.');
});

it('renders setup errors returned by Django', () => {
  renderPage('/setup/', { screen: 'setup', setup: {
    tokenRequired: false, username: 'admin', email: '', errors: { password: ['Password is too common.'] },
  } });
  expect(screen.getByRole('alert')).toHaveTextContent('Password is too common.');
});

it('rejects a mismatched password change before sending it', async () => {
  const user = userEvent.setup();
  renderPage('/password/change/', { screen: 'account' });
  await user.type(screen.getByLabelText(/^Current password/), 'old-password');
  await user.type(screen.getByLabelText(/^New password/), 'new-password');
  await user.type(screen.getByLabelText(/^Confirm new password/), 'other-password');
  await user.click(screen.getByRole('button', { name: /Update password/ }));
  expect(screen.getByRole('alert')).toHaveTextContent('The new passwords do not match.');
});
