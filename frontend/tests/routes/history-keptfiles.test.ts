/**
 * Component tests for what the history page says about files kept with a mod.
 *
 * Setup: the page is mounted with one installed mod and a canned result of
 * disabling or removing it from its entry. Assertions read the note above the
 * entries. Reason: presets vanish from the game folder together with the mod,
 * and the history is one of the places a player takes a mod out from.
 */

import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import Page from '../../src/routes/history/+page.svelte';
import { apiError } from '../support/errors';
import { commitInfo, modInfo } from '../support/factories';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

const GAME_DIR = '/games/SPT';
const PRESETS = ['SAIN/Presets/a.json', 'SAIN/Presets/b.json'];

const OPERATIONS = [
	{ button: 'Disable', rpcName: 'disable_mod', state: 'disabled', wayBack: 'enable' },
	{ button: 'Remove', rpcName: 'remove_mod', state: undefined, wayBack: 'install' }
] as const;

type Operation = (typeof OPERATIONS)[number];

function answer({ state }: Operation, kept_files: string[]): Record<string, unknown> {
	const common = { name: 'SAIN', commit: 'ffff', files: [], kept_files };
	return state === undefined
		? { ...common, warnings: [], cleanup: null }
		: { ...common, state, notice: '' };
}

async function takeOut({ button }: Operation): Promise<void> {
	const user = userEvent.setup();
	await user.click(await screen.findByRole('button', { name: button }));
	await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: button }));
}

beforeEach(() => {
	localStorage.setItem('sptmod.game_dir', GAME_DIR);
	rpc.returns('history', [
		commitInfo({ subject: 'mod: SAIN 1.0.0', trailers: { Mod: 'SAIN', 'Mod-State': 'installed' } })
	]);
	rpc.returns('list_mods', [modInfo({ name: 'SAIN', state: 'installed' })]);
});

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	setSubNav([], null);
});

it.each(OPERATIONS)('$button names the kept files and what brings them back', async (operation) => {
	rpc.returns(operation.rpcName, answer(operation, PRESETS));
	render(Page);

	await takeOut(operation);

	expect(
		await screen.findByText(
			`2 files you or the game created in the folder of SAIN are kept and come back when you ${operation.wayBack} it again: ${PRESETS.join(', ')}`
		)
	).toBeInTheDocument();
});

it.each(OPERATIONS)('$button says nothing when no file was kept', async (operation) => {
	rpc.returns(operation.rpcName, answer(operation, []));
	render(Page);

	await takeOut(operation);

	await vi.waitFor(() => expect(rpc.payloads('history')).toHaveLength(2));
	expect(rpc.payloads(operation.rpcName)).toHaveLength(1);
	expect(screen.queryByText(/kept/)).toBeNull();
});

it('drops the note of the last operation when the next one fails', async () => {
	const [disable, remove] = OPERATIONS;
	rpc.returns('disable_mod', answer(disable, PRESETS));
	rpc.rejects('remove_mod', apiError('The files are gone.', 'MOD_MISSING'));
	render(Page);
	await takeOut(disable);
	expect(await screen.findByText(/are kept/)).toBeInTheDocument();

	await takeOut(remove);

	expect(await screen.findByText('The files are gone.')).toBeInTheDocument();
	expect(screen.queryByText(/are kept/)).toBeNull();
});
