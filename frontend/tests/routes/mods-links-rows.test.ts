/**
 * Component tests for the Forge link of a single mod, reached from its row.
 *
 * Setup: the mods page is mounted against a stand-in backend with a linked mod,
 * its second half, an own mod, one with a suggestion and one that is not
 * installed. Assertions read the row menu, the dialogs and what reached the
 * backend. Reason: the menu is the only way to link a mod without a suggestion
 * and the only way to take a link back, which stops the updates of a mod.
 */

import { render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { clearFilter } from '$lib/filterstate';
import { setGameDir, setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import Page from '../../src/routes/+page.svelte';
import { apiError } from '../support/errors';
import { launchStatus, modInfo } from '../support/factories';
import {
	candidate,
	createGate,
	dialogButton,
	forgeRow,
	localRow,
	pageReady,
	rowOf,
	stubLinkBackend,
	suggestion,
	unlinkedMod
} from '../support/links';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn() }));

type User = ReturnType<typeof userEvent.setup>;

const GAME_DIR = '/games/link-rows';
const FAILURE = 'The disk is full.';
const LINK = 'Link to a Forge mod…';
const UNLINK = 'Remove Forge link';
const CONFIRM_TITLE = 'Remove the Forge link of sain-server?';

async function mount(): Promise<void> {
	render(Page);
	await pageReady();
}

/** A link action in the menu of the row called `row`. */
function linkAction(row: string, name: string): HTMLElement {
	return within(rowOf(row)).getByRole('button', { name });
}

async function openMenuAction(user: User, row: string, name: string): Promise<void> {
	await user.click(within(rowOf(row)).getByLabelText('More actions'));
	await user.click(linkAction(row, name));
}

beforeEach(() => {
	localStorage.setItem('sptmod.game_dir', GAME_DIR);
	stubLinkBackend({
		catalog: [
			forgeRow(47, 'SAIN', { state: 'installed', installed_version: '1.0.0' }),
			forgeRow(48, 'Looting Bots'),
			localRow(-1, 'sain-client'),
			localRow(-2, 'own-mod'),
			localRow(-3, 'bots')
		],
		mods: [
			modInfo({ name: 'sain-server', forge_id: '47' }),
			modInfo({ name: 'sain-client', forge_id: '47', mod_type: 'client' }),
			unlinkedMod('own-mod', { state: 'disabled' }),
			unlinkedMod('bots')
		],
		suggestions: [suggestion('bots', [candidate(48, 'Looting Bots')])]
	});
});

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	clearFilter();
	setSubNav([], null);
	setGameDir(null);
});

describe('the mark of a row without a Forge page', () => {
	it.each([
		{ id: 'the second half of a linked mod', row: 'sain-client', mark: 'Linked', other: 'Local' },
		{ id: 'a mod without a link', row: 'own-mod', mark: 'Local', other: 'Linked' }
	])('is "$mark" for $id', async ({ row, mark, other }) => {
		await mount();

		expect(within(rowOf(row)).getByText(mark)).toBeInTheDocument();
		expect(within(rowOf(row)).queryByText(other)).toBeNull();
	});
});

describe('the link action of a row', () => {
	it.each([
		{ id: 'a linked mod', row: 'SAIN', offered: [UNLINK] },
		{ id: 'the second half of a linked mod', row: 'sain-client', offered: [UNLINK] },
		{ id: 'a disabled mod without a link', row: 'own-mod', offered: [LINK] },
		{ id: 'a mod that is not installed', row: 'Looting Bots', offered: [] }
	])('fits $id', async ({ row, offered }) => {
		await mount();

		const actions = within(rowOf(row)).queryAllByRole('button', { name: /Forge (mod…|link)$/ });

		expect(actions.map((action) => action.textContent?.trim())).toEqual(offered);
	});

	it('is off while the game runs', async () => {
		rpc.returns('launch_status', launchStatus({ client_running: true }));
		await mount();

		expect(linkAction('SAIN', UNLINK)).toBeDisabled();
		expect(linkAction('own-mod', LINK)).toBeDisabled();
	});

	it('is off in every row while mods are being linked', async () => {
		const user = userEvent.setup();
		const gate = createGate();
		rpc.handle('link_mods', () => gate.opened.then(() => []));
		await mount();
		await openMenuAction(user, 'bots', LINK);
		await user.click(dialogButton('Link 1 mod'));

		expect(linkAction('SAIN', UNLINK)).toBeDisabled();
		expect(linkAction('own-mod', LINK)).toBeDisabled();

		gate.open();
		await waitFor(() => {
			expect(linkAction('SAIN', UNLINK)).toBeEnabled();
			expect(linkAction('own-mod', LINK)).toBeEnabled();
		});
	});
});

describe('linking one mod from its row', () => {
	it('shows only its own suggestion and links it', async () => {
		const user = userEvent.setup();
		await mount();

		await openMenuAction(user, 'bots', LINK);

		const dialog = screen.getByRole('dialog', { name: 'Link bots to a Forge mod' });
		expect(within(dialog).getByRole('checkbox', { name: /Looks like Looting Bots/ })).toBeChecked();
		expect(within(dialog).getAllByRole('checkbox')).toHaveLength(1);
		await user.click(dialogButton('Link 1 mod'));
		await waitFor(() => {
			expect(linkAction('bots', UNLINK)).toBeEnabled();
		});
		expect(rpc.payloads('link_mods')).toEqual([
			{ path: GAME_DIR, links: [{ name: 'bots', mod_id: 48 }] }
		]);
	});

	it('asks for the mod right away when nothing is suggested', async () => {
		const user = userEvent.setup();
		await mount();

		await openMenuAction(user, 'own-mod', LINK);

		const dialog = screen.getByRole('dialog', { name: 'Link own-mod to a Forge mod' });
		expect(within(dialog).queryAllByRole('checkbox')).toEqual([]);
		expect(within(dialog).queryByRole('button', { name: /^Not this mod/ })).toBeNull();
		expect(dialogButton('Link mods')).toBeDisabled();
		await user.type(
			within(dialog).getByRole('textbox', { name: 'Search the Forge for own-mod' }),
			'looting'
		);
		await user.click(within(dialog).getByRole('button', { name: /^Looting Bots/ }));
		await user.click(dialogButton('Link 1 mod'));
		await waitFor(() => {
			expect(rpc.payloads('link_mods')).toEqual([
				{ path: GAME_DIR, links: [{ name: 'own-mod', mod_id: 48 }] }
			]);
		});
	});

	it('links nothing when the dialog is closed', async () => {
		const user = userEvent.setup();
		await mount();
		await openMenuAction(user, 'bots', LINK);

		await user.click(dialogButton('Close'));

		expect(screen.queryByRole('dialog')).toBeNull();
		expect(rpc.payloads('link_mods')).toEqual([]);
		expect(rpc.payloads('unlink_mod')).toEqual([]);
	});
});

describe('removing a link', () => {
	it('asks first, and changes nothing when the player closes the question', async () => {
		const user = userEvent.setup();
		await mount();

		await openMenuAction(user, 'SAIN', UNLINK);

		expect(screen.getByRole('dialog', { name: CONFIRM_TITLE })).toHaveTextContent(
			'The mod stays as it is and gets no more updates.'
		);
		await user.click(dialogButton('Close'));
		expect(screen.queryByRole('dialog')).toBeNull();
		expect(rpc.payloads('unlink_mod')).toEqual([]);
	});

	it('removes the link of exactly this half once confirmed', async () => {
		const user = userEvent.setup();
		await mount();
		await openMenuAction(user, 'sain-client', UNLINK);

		await user.click(dialogButton('Remove link'));

		await waitFor(() => {
			expect(linkAction('sain-client', LINK)).toBeEnabled();
		});
		expect(rpc.payloads('unlink_mod')).toEqual([{ path: GAME_DIR, name: 'sain-client' }]);
		expect(screen.queryByRole('dialog')).toBeNull();
		expect(within(rowOf('sain-client')).getByText('Local')).toBeInTheDocument();
		expect(linkAction('SAIN', UNLINK)).toBeEnabled();
	});

	it('blocks other changes meanwhile, and lets them go on after a failure', async () => {
		const user = userEvent.setup();
		const gate = createGate();
		rpc.handle('unlink_mod', async () => {
			await gate.opened;
			throw apiError(FAILURE, 'GIT_ERROR');
		});
		await mount();
		await openMenuAction(user, 'SAIN', UNLINK);
		await user.click(dialogButton('Remove link'));

		expect(dialogButton('Removing…')).toBeDisabled();
		expect(linkAction('own-mod', LINK)).toBeDisabled();
		await user.click(dialogButton('Close'));
		expect(screen.getByRole('dialog', { name: CONFIRM_TITLE })).toBeInTheDocument();

		gate.open();
		expect(await within(screen.getByRole('dialog')).findByText(FAILURE)).toBeInTheDocument();
		expect(dialogButton('Remove link')).toBeEnabled();
		expect(linkAction('own-mod', LINK)).toBeEnabled();
		expect(linkAction('SAIN', UNLINK)).toBeEnabled();
	});

	it('waits for an operation of another row', async () => {
		const user = userEvent.setup();
		const gate = createGate();
		rpc.handle('enable_mod', () => gate.opened.then(() => ({ name: 'own-mod' })));
		await mount();
		await user.click(within(rowOf('own-mod')).getAllByRole('button', { name: 'Enable' })[0]);
		await openMenuAction(user, 'SAIN', UNLINK);

		expect(dialogButton('Remove link')).toBeDisabled();

		gate.open();
		await waitFor(() => {
			expect(dialogButton('Remove link')).toBeEnabled();
		});
	});
});
