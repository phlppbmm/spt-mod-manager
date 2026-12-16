/**
 * Component tests for the suggested Forge links above the mod list and their review.
 *
 * Setup: the mods page is mounted against a stand-in backend that holds mods
 * without a link and what each could be on the Forge; linking and declining
 * change what it holds. Assertions read the page, the dialog and what reached
 * the backend. Reason: a wrong link lets an update replace the files of another
 * mod, so nothing may be linked but what the player sees selected.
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
	settle,
	stubLinkBackend,
	suggestion,
	unlinkedMod,
	type LinkBackend
} from '../support/links';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn() }));

type User = ReturnType<typeof userEvent.setup>;

const GAME_DIR = '/games/links';
const FAILURE = 'The disk is full.';
const REVIEW = 'Link mods to the Forge';

const SAIN = suggestion(
	'sain-server',
	[candidate(47, 'SAIN', { latest_version: '3.2.0', reason: 'identifier' })],
	{ installed_version: '3.0.0', source: 'sain.zip' }
);
const BOTS = suggestion('bots', [candidate(48, 'Looting Bots', { latest_version: '' })], {
	author: '',
	installed_version: ''
});
const REALISM = suggestion('realism', [
	candidate(51, 'Realism'),
	candidate(52, 'Realism Reborn')
]);
const DOUBTFUL = suggestion('doubtful', [candidate(53, 'Doubtful')], { clear: false });

let backend: LinkBackend;

function mount(...suggestions: LinkBackend['suggestions']): void {
	backend = stubLinkBackend({
		catalog: [
			forgeRow(3, 'Gamma', { state: 'update_available', installed_version: '1.0.0' }),
			forgeRow(60, 'Better SAIN'),
			...suggestions.map(({ name }, index) => localRow(-1 - index, name))
		],
		mods: [
			modInfo({ name: 'gamma', forge_id: '3' }),
			...suggestions.map(({ name }) => unlinkedMod(name))
		],
		suggestions
	});
	render(Page);
}

/** Mounts the page and opens the review from the line above the list. */
async function openReview(user: User, ...suggestions: LinkBackend['suggestions']): Promise<HTMLElement> {
	mount(...suggestions);
	await pageReady();
	await user.click(screen.getByRole('button', { name: 'Review' }));
	return screen.getByRole('dialog', { name: REVIEW });
}

/** The entry of the review for the installed mod `name`. */
function entryOf(name: string): HTMLElement {
	const heading = within(screen.getByRole('dialog'))
		.getAllByText(name, { selector: 'strong' })
		.find((element) => element.closest('label, button') === null);
	return heading?.closest('li') as HTMLElement;
}

/** The choice to link to the Forge mod called exactly `name`. */
function option(name: string): HTMLElement {
	const label = within(screen.getByRole('dialog'))
		.getByText(name, { selector: 'label strong' })
		.closest('label');
	return within(label as HTMLElement).getByRole('checkbox');
}

async function search(user: User, name: string, text: string): Promise<void> {
	await user.click(dialogButton(`Another mod for ${name}`));
	await user.type(screen.getByRole('textbox', { name: `Search the Forge for ${name}` }), text);
}

beforeEach(() => {
	localStorage.setItem('sptmod.game_dir', GAME_DIR);
});

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	clearFilter();
	setSubNav([], null);
	setGameDir(null);
});

describe('the line above the list', () => {
	it.each([
		{
			id: 'one mod',
			suggestions: [SAIN],
			text: '1 mod looks like a mod on the Forge. Link it so it can get updates.'
		},
		{
			id: 'several mods',
			suggestions: [SAIN, REALISM],
			text: '2 mods look like mods on the Forge. Link them so they can get updates.'
		}
	])('names $id and offers the review without opening it', async ({ suggestions, text }) => {
		mount(...suggestions);
		await pageReady();

		expect(screen.getByText(text)).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled();
		expect(screen.queryByRole('dialog')).toBeNull();
	});

	it('gives the reason instead of the button while there can be no suggestions', async () => {
		mount();
		backend.notice = 'Sync the catalog to get suggestions.';
		await pageReady();

		expect(screen.getByText('Sync the catalog to get suggestions.')).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Review' })).toBeNull();
	});

	it('is not there without suggestions', async () => {
		mount();
		await pageReady();

		expect(rowOf('Gamma')).toBeInTheDocument();
		expect(rpc.payloads('suggest_links')).toContainEqual({ path: GAME_DIR });
		expect(screen.queryByRole('button', { name: 'Review' })).toBeNull();
		expect(screen.queryByText(/on the Forge/)).toBeNull();
	});

	it('says that the suggestions failed and leaves the rest of the page working', async () => {
		const user = userEvent.setup();
		mount(SAIN);
		rpc.rejects('suggest_links', apiError(FAILURE, 'GIT_ERROR'));
		rpc.returns('update_mod', { name: 'gamma', version: '2.0.0', commit: 'c0ffee', warnings: [] });
		await pageReady();

		expect(
			screen.getByText(`Mods that look like mods on the Forge cannot be listed. ${FAILURE}`)
		).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Review' })).toBeNull();
		expect(rowOf('sain-server')).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: 'Update all (1)' }));
		expect(await screen.findByText('Updated 1 mod.')).toBeInTheDocument();
	});
});

describe('what the review shows', () => {
	it('tells what is installed, what it looks like and why', async () => {
		await openReview(userEvent.setup(), SAIN, BOTS);

		const sain = entryOf('sain-server');
		expect(sain).toHaveTextContent('by Local Author, installed 3.0.0');
		expect(sain).toHaveTextContent('sain.zip');
		expect(sain).toHaveTextContent(
			'Looks like SAIN on the Forge by Author of SAIN, latest version 3.2.0 (same identifier in its files)'
		);
		expect(within(sain).getByRole('link', { name: 'Open the Forge page of SAIN' })).toHaveAttribute(
			'href',
			'https://sp-mod.com/mod/47'
		);
		const bots = entryOf('bots');
		expect(bots).toHaveTextContent(/^bots installed version unknown/);
		expect(bots).toHaveTextContent(
			'Looks like Looting Bots on the Forge by Author of Looting Bots, no matching version known (matching name)'
		);
	});

	it('selects only the clear matches beforehand', async () => {
		await openReview(userEvent.setup(), SAIN, REALISM, DOUBTFUL);

		expect(option('SAIN')).toBeChecked();
		expect(option('Realism')).not.toBeChecked();
		expect(option('Realism Reborn')).not.toBeChecked();
		expect(option('Doubtful')).not.toBeChecked();
		expect(dialogButton('Link 1 mod')).toBeEnabled();
	});

	it('lets one of several candidates be chosen at a time, or none', async () => {
		const user = userEvent.setup();
		await openReview(user, REALISM);
		expect(dialogButton('Link mods')).toBeDisabled();

		await user.click(option('Realism'));
		expect(option('Realism')).toBeChecked();

		await user.click(option('Realism Reborn'));
		expect(option('Realism')).not.toBeChecked();
		expect(option('Realism Reborn')).toBeChecked();
		expect(dialogButton('Link 1 mod')).toBeEnabled();

		await user.click(option('Realism Reborn'));
		expect(option('Realism Reborn')).not.toBeChecked();
		expect(dialogButton('Link mods')).toBeDisabled();
	});

	it('selects and unselects all clear matches at once, and nothing else', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, BOTS, REALISM);
		await user.click(option('Realism'));

		await user.click(dialogButton('Unselect all clear matches'));
		expect(option('SAIN')).not.toBeChecked();
		expect(option('Looting Bots')).not.toBeChecked();
		expect(option('Realism')).toBeChecked();

		await user.click(dialogButton('Select all clear matches'));
		expect(option('SAIN')).toBeChecked();
		expect(option('Looting Bots')).toBeChecked();
		expect(option('Realism')).toBeChecked();
		expect(dialogButton('Link 3 mods')).toBeEnabled();
	});
});

describe('linking from the review', () => {
	it('sends exactly the selected links in one call and leaves the rest suggested', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, BOTS, REALISM, DOUBTFUL);
		await user.click(option('Looting Bots'));
		await user.click(option('Realism Reborn'));

		await user.click(dialogButton('Link 2 mods'));

		await waitFor(() => {
			expect(screen.queryByRole('dialog')).toBeNull();
		});
		expect(rpc.payloads('link_mods')).toEqual([
			{
				path: GAME_DIR,
				links: [
					{ name: 'sain-server', mod_id: 47 },
					{ name: 'realism', mod_id: 52 }
				]
			}
		]);
		expect(await screen.findByText(/^2 mods look like mods on the Forge/)).toBeInTheDocument();
	});

	it('links a single mod, after which the line is gone', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN);

		await user.click(dialogButton('Link 1 mod'));

		await waitFor(() => {
			expect(screen.queryByRole('button', { name: 'Review' })).toBeNull();
		});
		expect(rpc.payloads('link_mods')).toEqual([
			{ path: GAME_DIR, links: [{ name: 'sain-server', mod_id: 47 }] }
		]);
		expect(screen.queryByRole('dialog')).toBeNull();
	});

	it('suggests a linked mod no longer although the suggestions cannot be loaded again', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, REALISM);
		rpc.rejects('suggest_links', apiError(FAILURE, 'GIT_ERROR'));

		await user.click(dialogButton('Link 1 mod'));

		expect(await screen.findByText(new RegExp(FAILURE))).toBeInTheDocument();
		expect(screen.getByText(/^1 mod looks like a mod on the Forge/)).toBeInTheDocument();
	});

	it('keeps the dialog and the choices when it fails, and works on the next try', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, REALISM);
		await user.click(option('Realism'));
		rpc.rejects('link_mods', apiError(FAILURE, 'GIT_ERROR'));

		await user.click(dialogButton('Link 2 mods'));

		expect(await within(screen.getByRole('dialog')).findByText(FAILURE)).toBeInTheDocument();
		expect(option('SAIN')).toBeChecked();
		expect(option('Realism')).toBeChecked();
		expect(screen.getByRole('button', { name: 'Update all (1)' })).toBeEnabled();

		rpc.returns('link_mods', []);
		await user.click(dialogButton('Link 2 mods'));
		await waitFor(() => {
			expect(screen.queryByRole('dialog')).toBeNull();
		});
		const [failed, repeated] = rpc.payloads('link_mods');
		expect(repeated).toEqual(failed);
	});

	it('lets nothing else change mods meanwhile and cannot be closed', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, BOTS);
		const gate = createGate();
		rpc.handle('link_mods', () => gate.opened.then(() => []));

		await user.click(dialogButton('Link 2 mods'));

		expect(dialogButton('Linking…')).toBeDisabled();
		expect(option('SAIN')).toBeDisabled();
		expect(dialogButton('Not this mod: bots')).toBeDisabled();
		expect(screen.getByRole('button', { name: 'Update all (1)' })).toBeDisabled();
		expect(within(rowOf('Gamma')).getByRole('button', { name: 'Update' })).toBeDisabled();
		await user.click(dialogButton('Close'));
		expect(screen.getByRole('dialog', { name: REVIEW })).toBeInTheDocument();

		gate.open();
		await waitFor(() => {
			expect(screen.queryByRole('dialog')).toBeNull();
			expect(screen.getByRole('button', { name: 'Update all (1)' })).toBeEnabled();
		});
	});

	it('is off while the game runs', async () => {
		const user = userEvent.setup();
		mount(SAIN, BOTS);
		rpc.returns('launch_status', launchStatus({ client_running: true }));
		await pageReady();
		await user.click(screen.getByRole('button', { name: 'Review' }));

		for (const name of [
			'Link 2 mods',
			'Unselect all clear matches',
			'Not this mod: bots',
			'Another mod for bots'
		]) {
			expect(dialogButton(name)).toBeDisabled();
		}
		expect(option('SAIN')).toBeDisabled();
	});

	it('waits for an operation of a row', async () => {
		const user = userEvent.setup();
		mount(SAIN);
		const gate = createGate();
		rpc.handle('update_mod', () => gate.opened.then(() => ({ name: 'gamma', warnings: [] })));
		await pageReady();
		await user.click(within(rowOf('Gamma')).getByRole('button', { name: 'Update' }));
		await user.click(screen.getByRole('button', { name: 'Review' }));

		expect(dialogButton('Link 1 mod')).toBeDisabled();
		expect(dialogButton('Not this mod: sain-server')).toBeDisabled();

		gate.open();
		await waitFor(() => {
			expect(dialogButton('Link 1 mod')).toBeEnabled();
		});
	});
});

describe('declining a suggestion', () => {
	it('tells the backend, drops the entry and links only the others', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, BOTS);

		await user.click(dialogButton('Not this mod: sain-server'));

		await waitFor(() => {
			expect(dialogButton('Link 1 mod')).toBeEnabled();
		});
		expect(rpc.payloads('unlink_mod')).toEqual([{ path: GAME_DIR, name: 'sain-server' }]);
		expect(within(screen.getByRole('dialog')).queryByText('sain-server')).toBeNull();
		expect(screen.getByText(/^1 mod looks like a mod on the Forge/)).toBeInTheDocument();

		await user.click(dialogButton('Link 1 mod'));
		await waitFor(() => {
			expect(rpc.payloads('link_mods')).toEqual([
				{ path: GAME_DIR, links: [{ name: 'bots', mod_id: 48 }] }
			]);
		});
	});

	it('closes the review after the last entry, without linking anything', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN);

		await user.click(dialogButton('Not this mod: sain-server'));

		await waitFor(() => {
			expect(screen.queryByRole('dialog')).toBeNull();
		});
		expect(screen.queryByRole('button', { name: 'Review' })).toBeNull();
		expect(rpc.payloads('link_mods')).toEqual([]);
	});

	it('keeps the entry and shows the message when it fails', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN);
		rpc.rejects('unlink_mod', apiError(FAILURE, 'GIT_ERROR'));

		await user.click(dialogButton('Not this mod: sain-server'));

		expect(await within(screen.getByRole('dialog')).findByText(FAILURE)).toBeInTheDocument();
		expect(option('SAIN')).toBeChecked();
		expect(dialogButton('Not this mod: sain-server')).toBeEnabled();
		expect(screen.getByRole('button', { name: 'Update all (1)' })).toBeEnabled();
	});
});

describe('picking another mod', () => {
	it('links to the mod found in the search instead of the suggested one', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN);

		await search(user, 'sain-server', 'better');
		await user.click(dialogButton('Better SAIN by Author of Better SAIN, latest version 2.0.0'));

		expect(screen.queryByRole('textbox', { name: 'Search the Forge for sain-server' })).toBeNull();
		expect(option('SAIN')).not.toBeChecked();
		expect(option('Better SAIN')).toBeChecked();
		expect(entryOf('sain-server')).toHaveTextContent(
			'Link to Better SAIN on the Forge by Author of Better SAIN, latest version 2.0.0 (picked by you)'
		);
		await user.click(dialogButton('Link 1 mod'));
		await waitFor(() => {
			expect(rpc.payloads('link_mods')).toEqual([
				{ path: GAME_DIR, links: [{ name: 'sain-server', mod_id: 60 }] }
			]);
		});
	});

	it('never offers a mod that is only in the folder', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN, BOTS);

		await search(user, 'sain-server', 'bots');

		expect(
			within(entryOf('sain-server')).getByText('No mod on the Forge matches this search.')
		).toBeInTheDocument();
		expect(within(entryOf('sain-server')).queryByRole('button', { name: /^bots/ })).toBeNull();
	});

	it('can be left again without a change', async () => {
		const user = userEvent.setup();
		await openReview(user, SAIN);
		await search(user, 'sain-server', 'better');

		await user.click(dialogButton('Another mod for sain-server'));
		await settle();

		expect(screen.queryByRole('textbox', { name: 'Search the Forge for sain-server' })).toBeNull();
		expect(option('SAIN')).toBeChecked();
	});
});
