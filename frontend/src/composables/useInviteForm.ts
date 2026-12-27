import { ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { getInviteInfo, type InviteInfoResponse, inviteUser } from '@/api/account';
import { createUserDirect } from '@/api/admin';
import { listRecipientTargetGroups } from '@/api/groups';
import { useApiError } from '@/composables/useApiError';
import { useUiStore } from '@/stores/ui';
import type { GroupResponse, UserRole } from '@/types/api';
import { formatDateInSiteTime } from '@/utils/datetime';

/**
 * State machine for the "Invite a user" modal in the admin users view.
 * Owns the form fields, group-checkbox state, submit lifecycle, and the
 * toast-on-success side effect. The view binds inputs to the returned
 * refs and calls `openInviteForm()` / `closeInviteForm()` / `onInvite()`.
 *
 * Two modes share the form: send an invite email (default), or - when
 * `createDirectly` is on - create the account immediately with an
 * admin-set password (email pre-verified, no invite). `onUserCreated`
 * lets the view refresh its user list after a direct create, `onInviteSent`
 * its pending-invite list after an invite.
 */
export function useInviteForm(opts: { onUserCreated?: () => void; onInviteSent?: () => void } = {}) {
  const { t, locale } = useI18n();
  const { describe } = useApiError();
  const ui = useUiStore();

  const showInviteForm = ref(false);
  const inviteEmail = ref('');
  const inviteDisplayName = ref('');
  const inviteRole = ref<UserRole>('client');
  const inviting = ref(false);
  const inviteError = ref<string | null>(null);
  const availableGroups = ref<GroupResponse[]>([]);
  const selectedGroupIds = ref<number[]>([]);
  // "Skip invite" mode: create the account now with this password.
  const createDirectly = ref(false);
  const invitePassword = ref('');
  // How long a link stays valid, and whether a mail leaves at all. Null until
  // loaded, and when the request fails: the form then says neither.
  const inviteInfo = ref<InviteInfoResponse | null>(null);

  function resetInviteForm() {
    inviteEmail.value = '';
    inviteDisplayName.value = '';
    inviteRole.value = 'client';
    selectedGroupIds.value = [];
    inviteError.value = null;
    createDirectly.value = false;
    invitePassword.value = '';
  }

  function closeInviteForm() {
    showInviteForm.value = false;
    resetInviteForm();
  }

  async function openInviteForm() {
    showInviteForm.value = true;
    // Every time: an admin may have set up mail since the form was last open.
    getInviteInfo().then(
      ({ data }) => (inviteInfo.value = data),
      () => (inviteInfo.value = null),
    );
    // Lazy-load groups the first time the form is opened: every group, for
    // an employee too - the customer's new contact goes into that customer's
    // group whoever invites them. (It asked for the admin's list, which an
    // employee is refused, so an employee was offered no group at all.)
    if (availableGroups.value.length === 0) {
      try {
        const { data } = await listRecipientTargetGroups();
        availableGroups.value = data.items;
      } catch {
        /* leave empty - checkbox section just won't render */
      }
    }
  }

  function toggleGroup(id: number) {
    const idx = selectedGroupIds.value.indexOf(id);
    if (idx === -1) {
      selectedGroupIds.value = [...selectedGroupIds.value, id];
    } else {
      selectedGroupIds.value = selectedGroupIds.value.filter((g) => g !== id);
    }
  }

  function _formatDate(iso: string | null): string {
    return formatDateInSiteTime(iso, locale.value);
  }

  async function onInvite() {
    inviting.value = true;
    inviteError.value = null;
    try {
      if (createDirectly.value) {
        const { data } = await createUserDirect({
          email: inviteEmail.value,
          display_name: inviteDisplayName.value,
          password: invitePassword.value,
          target_role: inviteRole.value,
          initial_group_ids: selectedGroupIds.value,
        });
        ui.pushToast(t('admin_users.user_created', { email: data.email }), 'success');
        closeInviteForm();
        opts.onUserCreated?.();
        return;
      }
      const { data } = await inviteUser({
        email: inviteEmail.value,
        display_name_hint: inviteDisplayName.value,
        target_role: inviteRole.value,
        initial_group_ids: selectedGroupIds.value,
      });
      const said = { hint: data.email, expires: _formatDate(data.expires_at) };
      if (inviteInfo.value && !inviteInfo.value.sends_mail) {
        // Created, and nothing left: "sent" would be the old lie in a toast.
        ui.pushToast(t('admin_users.invite_created_no_mail', said), 'warn', 8000);
      } else {
        ui.pushToast(t('admin_users.invite_sent', said), 'success');
      }
      closeInviteForm();
      opts.onInviteSent?.();
    } catch (err) {
      inviteError.value = describe(err);
    } finally {
      inviting.value = false;
    }
  }

  return {
    // state
    showInviteForm,
    inviteEmail,
    inviteDisplayName,
    inviteRole,
    inviting,
    inviteError,
    availableGroups,
    selectedGroupIds,
    inviteInfo,
    createDirectly,
    invitePassword,
    // methods
    openInviteForm,
    closeInviteForm,
    toggleGroup,
    onInvite,
  };
}
