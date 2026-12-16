/**
 * Component tests for what the mod browser says about kept files.
 *
 * Setup: `ModsView` is mounted with installed or disabled mods and canned
 * answers that name files the player or the game created. Assertions read the
 * messages shown after the player used a row or a bulk action. Reason: these
 * files leave the game folder together with the mod, so a player who is not
 * told would take their presets for lost.
 */

import { render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { ModInfo } from '$lib/api/client';
import { clearFilter } from '$lib/filterstate';
import { setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import ModsView from '$lib/components/ModsView.svelte';
import { catalogEntry, catalogMod, modInfo, statusReport } from '../support/factories';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

const GAME_DIR = '/games/SPT';

type User = ReturnType<typeof userEvent.setup>;
type Kept = Record<string, string[]>;

/** Mount the browser with Alpha and Beta, whose own names are alpha-own and beta-own. */
async function mount(state: ModInfo['state']): Promise<void> {
	rpc.returns(
		'browse_catalog',
		['Alpha', 'Beta'].map((name, index) =>
			catalogEntry({
				mod: catalogMod({ id: index + 1, name }),
				state: 'installed',
				installed_version: '1.0.0'
			})
		)
	);
	rpc.returns('status', statusReport());
	rpc.returns('list_mods', [
		modInfo({ name: 'alpha-own', forge_id: '1', state }),
		modInfo({ name: 'beta-own', forge_id: '2', state })
	]);
	rpc.returns('list_favorites', { mod_ids: [] });
	rpc.returns('plan_profile_cleanup', {
		mod: 'alpha-own',
		profiles: [],
		removals: [],
		untouched: [],
		warnings: []
	});
	render(ModsView, {
		props: {
			path: GAME_DIR,
			refreshKey: 0,
			locked: false,
			sptVersion: '4.1.0',
			onbusy: () => undefined,
			onupdatable: () => undefined
		}
	});
	await screen.findByLabelText('Select Alpha');
}

/** Answer `call` with the kept files of the mod it names. */
function answer(call: string, kept: Kept): void {
	rpc.handle(call, (payload) => {
		const { name } = payload as { name: string };
		return { name, kept_files: kept[name] };
	});
}

/** The messages above the mod list; none when the box is not there. */
function shownMessages(): (string | null)[] {
	const box = screen.queryByRole('button', { name: 'Got it' })?.parentElement;
	return [...(box?.querySelectorAll('p') ?? [])].map((line) => line.textContent);
}

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	clearFilter();
	setSubNav([], null);
});

describe('the files kept of a mod changed in its row', () => {
	const CASES: {
		id: string;
		call: string;
		state: ModInfo['state'];
		button: string;
		confirmed: boolean;
		message: string;
	}[] = [
		{
			id: 'disabling',
			call: 'disable_mod',
			state: 'installed',
			button: 'Disable',
			confirmed: true,
			message:
				'2 files you or the game created in the folder of alpha-own are kept and come back when you enable it again: a.json, b.json'
		},
		{
			id: 'disabling from the menu',
			call: 'disable_mod',
			state: 'installed',
			button: 'Disable',
			confirmed: false,
			message:
				'2 files you or the game created in the folder of alpha-own are kept and come back when you enable it again: a.json, b.json'
		},
		{
			id: 'enabling',
			call: 'enable_mod',
			state: 'disabled',
			button: 'Enable',
			confirmed: false,
			message:
				'2 files you or the game created in the folder of alpha-own are still kept but were not put back, because their folder is not there any more: a.json, b.json'
		},
		{
			id: 'removing',
			call: 'remove_mod',
			state: 'installed',
			button: 'Remove',
			confirmed: true,
			message:
				'2 files you or the game created in the folder of alpha-own are kept and come back when you install it again: a.json, b.json'
		}
	];

	/** Use `button` of Alpha's row and wait until the row can be used again. */
	async function change(user: User, button: string, confirmed: boolean): Promise<void> {
		const row = screen.getByLabelText('Select Alpha').closest<HTMLElement>('[role="row"]');
		const menu = row?.querySelector('details');
		if (!row || !menu) {
			throw new Error('the row of Alpha is not rendered');
		}
		const inMenu = button === 'Remove' || !confirmed;
		const [first] = within(inMenu ? menu : row).getAllByRole('button', { name: button });
		if (inMenu) {
			await user.click(within(row).getByLabelText('More actions'));
		}
		await user.click(first);
		if (confirmed) {
			const dialog = await screen.findByRole('dialog', { name: `${button} Alpha?` });
			await user.click(within(dialog).getByRole('button', { name: button }));
		}
		await waitFor(() => expect(first).toBeEnabled());
	}

	it.each(CASES)('are named after $id', async ({ call, state, button, confirmed, message }) => {
		answer(call, { 'alpha-own': ['a.json', 'b.json'] });
		await mount(state);

		await change(userEvent.setup(), button, confirmed);

		expect(shownMessages()).toEqual([message]);
	});

	it.each(CASES)('are not mentioned after $id without any', async ({ call, state, button, confirmed }) => {
		answer(call, { 'alpha-own': [] });
		await mount(state);

		await change(userEvent.setup(), button, confirmed);

		expect(rpc.payloads(call)).toHaveLength(1);
		expect(shownMessages()).toEqual([]);
	});
});

describe('the files kept of mods changed together', () => {
	const CASES: {
		id: string;
		call: string;
		state: ModInfo['state'];
		button: string;
		messages: string[];
	}[] = [
		{
			id: 'disabling',
			call: 'disable_mod',
			state: 'installed',
			button: 'Disable (2)',
			messages: [
				'1 file you or the game created in the folder of alpha-own is kept and comes back when you enable it again: a.json',
				'2 files you or the game created in the folder of beta-own are kept and come back when you enable it again: b.json, c.json'
			]
		},
		{
			id: 'enabling',
			call: 'enable_mod',
			state: 'disabled',
			button: 'Enable (2)',
			messages: [
				'1 file you or the game created in the folder of alpha-own is still kept but was not put back, because its folder is not there any more: a.json',
				'2 files you or the game created in the folder of beta-own are still kept but were not put back, because their folder is not there any more: b.json, c.json'
			]
		}
	];

	/** Run the bulk action on both mods and wait until it dropped the selection. */
	async function changeBoth(user: User, button: string): Promise<void> {
		await user.click(screen.getByLabelText('Select Alpha'));
		await user.click(screen.getByLabelText('Select Beta'));
		await user.click(await screen.findByRole('button', { name: button }));
		await waitFor(() => expect(screen.getByLabelText('Select Alpha')).not.toBeChecked());
	}

	it.each(CASES)('are named mod by mod after $id', async ({ call, state, button, messages }) => {
		answer(call, { 'alpha-own': ['a.json'], 'beta-own': ['b.json', 'c.json'] });
		await mount(state);

		await changeBoth(userEvent.setup(), button);

		expect(shownMessages()).toEqual(messages);
	});

	it.each(CASES)('are not mentioned after $id without any', async ({ call, state, button }) => {
		answer(call, { 'alpha-own': [], 'beta-own': [] });
		await mount(state);

		await changeBoth(userEvent.setup(), button);

		expect(rpc.payloads(call)).toHaveLength(2);
		expect(shownMessages()).toEqual([]);
	});
});
