/**
 * Component tests for creating a new SPT installation.
 *
 * Setup: `NewInstallation` is mounted with a stubbed folder picker and canned
 * answers for the games, the releases, the plan and the creation. Assertions
 * read what the player sees and the payloads the real `$lib/api/client`
 * produced. Reason: the player decides on tens of gigabytes from this screen
 * alone, and the creation goes on for long after the screen was left.
 */

import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { open } from '@tauri-apps/plugin-dialog';
import { openUrl } from '@tauri-apps/plugin-opener';

import type {
	CreateNewInstallationResponse,
	LiveClient,
	NewInstallationPlan
} from '$lib/api/client';
import { dismissCreation } from '$lib/newinstallation';

import NewInstallation from '$lib/components/NewInstallation.svelte';
import { apiError } from '../support/errors';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn(() => Promise.resolve()) }));

const STEAM: LiveClient = {
	path: '/steam/build',
	version: '1.3.5.1.48982',
	build: 48982,
	size: 85_000_000_000,
	origin: 'Steam'
};
const OLD: LiveClient = {
	path: '/old/eft',
	version: '0.16.9.0.40087',
	build: 40087,
	size: 60_000_000_000,
	origin: 'Battlestate launcher'
};
const RELEASES = [
	{ spt_version: '5.0.0', client_build: 48982, download_size: 250_000_000 },
	{ spt_version: '4.1.2', client_build: 40087, download_size: null }
];
const STEPS = [
	{ name: 'check', title: 'Check your game', size: 0 },
	{ name: 'copy', title: 'Copy your game', size: 85_000_000_000 },
	{ name: 'later-stage', title: 'Do something new', size: 0 }
];

interface PlanRequest {
	source: string;
	target: string | null;
	spt_version: string | null;
}

interface CreateRequest {
	operation_id: string;
}

function plan(request: PlanRequest, overrides: Partial<NewInstallationPlan> = {}): NewInstallationPlan {
	const source =
		[STEAM, OLD].find((game) => game.path === request.source) ??
		({ ...STEAM, path: request.source, origin: 'chosen' } satisfies LiveClient);
	const wanted = request.spt_version === '4.1.2' ? 40087 : 48982;
	const verdict = source.build === wanted ? 'fits' : source.build > wanted ? 'newer' : 'too_old';
	return {
		source,
		target: request.target,
		spt_version: request.spt_version ?? '5.0.0',
		client_build: wanted,
		verdict,
		message: { fits: 'It matches.', newer: 'It is ahead.', too_old: 'Update your game first.' }[
			verdict
		],
		steps: STEPS,
		copy_size: 85_000_000_000,
		shares_data: false,
		download_size: 250_000_000,
		needed_space: 86_000_000_000,
		free_space: 200_000_000_000,
		continues: false,
		ready: verdict === 'fits' && request.target !== null,
		problem: verdict === 'fits' ? '' : 'This game cannot be used.',
		warnings: [],
		...overrides
	};
}

function stub(games: LiveClient[], overrides: Partial<NewInstallationPlan> = {}): void {
	rpc.returns('find_live_clients', games);
	rpc.returns('list_installable_releases', RELEASES);
	rpc.handle('plan_new_installation', (payload) => {
		const request = payload as PlanRequest;
		return plan(request, request.target === null ? {} : overrides);
	});
}

function mount(): { opened: string[]; closed: () => number; unmount: () => void } {
	const opened: string[] = [];
	let closed = 0;
	const { unmount } = render(NewInstallation, {
		props: { onopen: (path: string) => opened.push(path), onclose: () => (closed += 1) }
	});
	return { opened, closed: () => closed, unmount };
}

/** Answers `create_new_installation` when the test says so. */
function creation(): {
	finish: (result?: Partial<CreateNewInstallationResponse>) => void;
	fail: (cause: unknown) => void;
	progress: (step: string, percent: number, message: string) => void;
} {
	let finish: (result: unknown) => void = () => {};
	let fail: (cause: unknown) => void = () => {};
	let operation = '';
	rpc.handle('create_new_installation', (payload) => {
		operation = (payload as CreateRequest).operation_id;
		return new Promise((resolve, reject) => {
			finish = resolve;
			fail = reject;
		});
	});
	return {
		finish: (result = {}) =>
			finish({
				game_dir: '/new',
				spt_version: '5.0.0',
				client_build: 48982,
				warnings: [],
				operation_id: operation,
				...result
			}),
		fail: (cause) => fail(cause),
		progress: (step, percent, message) =>
			rpc.progress({ operation_id: operation, step, percent, message })
	};
}

type User = ReturnType<typeof userEvent.setup>;

async function chooseTarget(user: User, folder = '/new'): Promise<void> {
	vi.mocked(open).mockResolvedValue(folder);
	await user.click(await screen.findByRole('button', { name: /browse/i }));
}

async function start(user: User): Promise<void> {
	await chooseTarget(user);
	const button = await screen.findByRole('button', { name: 'Create' });
	await vi.waitFor(() => expect(button).toBeEnabled());
	await user.click(button);
	await screen.findByRole('progressbar');
	await vi.waitFor(() => expect(rpc.payloads('create_new_installation')).toHaveLength(1));
}

beforeEach(() => {
	stub([STEAM]);
});

afterEach(() => {
	dismissCreation();
	rpc.reset();
	vi.mocked(open).mockReset();
	vi.mocked(openUrl).mockClear();
});

describe('finding the game', () => {
	it('shows every game with its size, folder and what to do, and picks the one that fits', async () => {
		stub([OLD, STEAM]);
		mount();

		const steam = await screen.findByRole('radio', { name: /steam\/build/ });
		const old = screen.getByRole('radio', { name: /old\/eft/ });
		await vi.waitFor(() => expect(steam).toBeChecked());
		expect(old).not.toBeChecked();
		expect(steam).toHaveAccessibleName(/Steam.*1\.3\.5\.1\.48982.*85\.0 GB/);
		expect(steam).toHaveAccessibleName(/Fits.*It matches\./);
		expect(old).toHaveAccessibleName(/Too old.*Update your game first\./);
	});

	it('judges the games again for another SPT version', async () => {
		const user = userEvent.setup();
		stub([OLD, STEAM]);
		mount();
		const version = await screen.findByRole('combobox', { name: 'SPT version' });
		expect(version).toHaveValue('5.0.0');

		await user.selectOptions(version, '4.1.2');

		await vi.waitFor(() =>
			expect(screen.getByRole('radio', { name: /old\/eft/ })).toHaveAccessibleName(/Fits/)
		);
		expect(screen.getByRole('radio', { name: /steam\/build/ })).toHaveAccessibleName(
			/Newer.*It is ahead\./
		);
	});

	it('stops with a plain message without a game, and goes on with a folder picked by hand', async () => {
		const user = userEvent.setup();
		stub([]);
		mount();
		expect(await screen.findByText(/No Escape from Tarkov was found/)).toBeInTheDocument();
		expect(screen.queryByRole('combobox', { name: 'SPT version' })).not.toBeInTheDocument();
		vi.mocked(open).mockResolvedValue('/picked/eft');

		await user.click(screen.getByRole('button', { name: /choose its folder/i }));

		const picked = await screen.findByRole('radio', { name: /picked\/eft/ });
		expect(picked).toBeChecked();
		expect(picked).toHaveAccessibleName(/Chosen by you/);
		expect(screen.getByRole('combobox', { name: 'SPT version' })).toBeInTheDocument();
	});

	it('selects a game that is listed already instead of showing it twice', async () => {
		const user = userEvent.setup();
		stub([STEAM, OLD]);
		mount();
		await screen.findByRole('radio', { name: /old\/eft/ });
		vi.mocked(open).mockResolvedValue('/old/eft');

		await user.click(screen.getByRole('button', { name: /choose its folder/i }));

		await vi.waitFor(() =>
			expect(screen.getByRole('radio', { name: /old\/eft/ })).toBeChecked()
		);
		expect(screen.getAllByRole('radio')).toHaveLength(2);
	});

	it.each([
		{
			id: 'the folder holds no game',
			arrange: () => {
				vi.mocked(open).mockResolvedValue('/empty');
				rpc.rejects('plan_new_installation', apiError('No game there.', 'LIVE_CLIENT_UNUSABLE'));
			},
			message: 'No game there.'
		},
		{
			id: 'no folder dialog is available',
			arrange: () => vi.mocked(open).mockRejectedValue(new Error('No dialog.')),
			message: 'No dialog.'
		}
	])('says why when $id', async ({ arrange, message }) => {
		const user = userEvent.setup();
		stub([]);
		mount();
		const button = await screen.findByRole('button', { name: /choose its folder/i });
		arrange();

		await user.click(button);

		expect(await screen.findByRole('alert')).toHaveTextContent(message);
		expect(button).toBeEnabled();
	});

	it('keeps a game picked while the others are still being judged', async () => {
		const user = userEvent.setup();
		let judgeSteam: () => void = () => {};
		rpc.handle('plan_new_installation', (payload) => {
			const request = payload as PlanRequest;
			return request.source === STEAM.path
				? new Promise((resolve) => (judgeSteam = () => resolve(plan(request))))
				: plan(request);
		});
		mount();
		await screen.findByText('Checking whether it fits…');
		vi.mocked(open).mockResolvedValue('/picked/eft');
		await user.click(screen.getByRole('button', { name: /choose its folder/i }));
		await screen.findByRole('radio', { name: /picked\/eft/ });

		judgeSteam();

		await vi.waitFor(() =>
			expect(screen.getByRole('radio', { name: /steam\/build/ })).toHaveAccessibleName(/Fits/)
		);
		expect(screen.getByRole('radio', { name: /picked\/eft/ })).toBeChecked();
	});

	it('lets the player choose between the games', async () => {
		const user = userEvent.setup();
		stub([STEAM, OLD]);
		mount();
		await chooseTarget(user);

		await user.click(screen.getByRole('radio', { name: /old\/eft/ }));

		expect(await screen.findByText('This game cannot be used.')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
	});

	it('goes on with the found games when the picked one is gone', async () => {
		const user = userEvent.setup();
		mount();
		await screen.findByRole('radio', { name: /Fits/ });
		vi.mocked(open).mockResolvedValue('/picked/eft');
		await user.click(screen.getByRole('button', { name: /choose its folder/i }));
		await screen.findByRole('radio', { name: /picked\/eft/ });
		rpc.handle('plan_new_installation', (payload) => {
			const request = payload as PlanRequest;
			if (request.source === '/picked/eft') {
				throw apiError('The folder is gone.', 'LIVE_CLIENT_UNUSABLE');
			}
			return plan(request);
		});

		await user.click(screen.getByRole('button', { name: 'Search again' }));

		expect(await screen.findByRole('alert')).toHaveTextContent('The folder is gone.');
		await vi.waitFor(() =>
			expect(screen.getByRole('radio', { name: /steam\/build/ })).toBeChecked()
		);
	});

	it('shows the reason beside a game that cannot be judged', async () => {
		rpc.rejects('plan_new_installation', apiError('It cannot be read.', 'LIVE_CLIENT_UNUSABLE'));
		mount();

		await vi.waitFor(() =>
			expect(screen.getByRole('radio', { name: /steam\/build/ })).toHaveAccessibleName(
				/It cannot be read\./
			)
		);
	});

	it('can be tried again when the SPT versions could not be looked up', async () => {
		const user = userEvent.setup();
		rpc.rejects('list_installable_releases', apiError('Not reachable.', 'SPT_SOURCE_UNREACHABLE'));
		mount();
		expect(await screen.findByRole('alert')).toHaveTextContent('Not reachable.');
		stub([STEAM]);

		await user.click(screen.getByRole('button', { name: 'Search again' }));

		expect(await screen.findByRole('radio', { name: /steam\/build/ })).toBeInTheDocument();
		expect(screen.queryByRole('alert')).not.toBeInTheDocument();
	});

	it('says so when no SPT version can be installed', async () => {
		rpc.returns('list_installable_releases', []);
		mount();

		expect(await screen.findByRole('alert')).toHaveTextContent(/no SPT version/i);
	});
});

describe('the overview', () => {
	it('lists the planned steps in order with the sizes and the space', async () => {
		const user = userEvent.setup();
		mount();
		await chooseTarget(user);

		const overview = await screen.findByRole('region', { name: 'What will happen' });
		const items = within(overview).getAllByRole('listitem');
		expect(items.map((item) => item.textContent?.replace(/\s+/g, ' ').trim())).toEqual([
			'Check your game',
			'Copy your game about 85.0 GB',
			'Do something new'
		]);
		expect(overview).toHaveTextContent(/Download\s*about 250 MB/);
		expect(overview).toHaveTextContent(/Space needed\s*about 86\.0 GB/);
		expect(overview).toHaveTextContent(/Space free\s*200\.0 GB/);
		expect(overview).not.toHaveTextContent(/no extra room/);
		expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled();
		expect(rpc.payloads('create_new_installation')).toEqual([]);
	});

	it('says when the copy takes no extra room', async () => {
		const user = userEvent.setup();
		stub([STEAM], { shares_data: true });
		mount();
		await chooseTarget(user);

		expect(await screen.findByText(/no extra room/)).toBeInTheDocument();
	});

	it('names the problem and does not start while the plan is not ready', async () => {
		const user = userEvent.setup();
		stub([STEAM], { ready: false, problem: 'There is not enough free space.' });
		mount();
		await chooseTarget(user);

		expect(await screen.findByText('There is not enough free space.')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
	});

	it('offers to continue an unfinished installation', async () => {
		const user = userEvent.setup();
		stub([STEAM], { continues: true });
		mount();
		await chooseTarget(user);

		expect(await screen.findByRole('button', { name: 'Continue' })).toBeEnabled();
		expect(screen.queryByRole('button', { name: 'Create' })).not.toBeInTheDocument();
	});

	it('shows what is wrong with the game and still lets the player start', async () => {
		const user = userEvent.setup();
		stub([STEAM], { warnings: ['2 files are missing.', 'Another thing.'] });
		mount();
		await chooseTarget(user);

		expect(await screen.findByText('2 files are missing.')).toHaveClass('warn-text');
		expect(screen.getByText('Another thing.')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled();
	});

	it('starts with a newer game that can be turned back, and says so before', async () => {
		const user = userEvent.setup();
		const newer = { ...STEAM, version: '1.4.0.0.49581', build: 49581 };
		const steps = [
			...STEPS.slice(0, 2),
			{ name: 'patch-download', title: 'Download the patches for the copy', size: 6_000_000_000 },
			{ name: 'patch', title: 'Turn the copy back to build 48982', size: 0 }
		];
		stub([OLD, newer]);
		rpc.handle('plan_new_installation', (payload) => {
			const request = payload as PlanRequest;
			const isNewer = request.source === newer.path;
			return plan(
				request,
				isNewer
					? { source: newer, verdict: 'newer', message: 'The copy is turned back.', steps, ready: request.target !== null, problem: '' }
					: {}
			);
		});
		const run = creation();
		mount();
		const game = await screen.findByRole('radio', { name: /steam\/build/ });
		await vi.waitFor(() => expect(game).toBeChecked());
		expect(game).toHaveAccessibleName(/Newer.*The copy is turned back\./);

		await user.type(screen.getByRole('textbox', { name: /folder for the new/i }), '/games/spt5');
		await user.tab();
		expect(await screen.findByText('Download the patches for the copy')).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: 'Create' }));

		expect(await screen.findByText('Turn the copy back to build 48982')).toBeInTheDocument();
		expect(rpc.payloads('create_new_installation')).toHaveLength(1);
		run.finish();
		expect(await screen.findByText(/is ready in/)).toBeInTheDocument();
	});

	it('says why a folder cannot be used', async () => {
		const user = userEvent.setup();
		mount();
		await screen.findByRole('radio', { name: /Fits/ });
		rpc.rejects(
			'plan_new_installation',
			apiError('The folder is not empty.', 'INSTALLATION_TARGET_UNUSABLE')
		);
		await chooseTarget(user);

		expect(await screen.findByRole('alert')).toHaveTextContent('The folder is not empty.');
		expect(screen.getByRole('button', { name: 'Create' })).toBeDisabled();
	});

	it('plans a typed folder, and nothing while the picker was closed without one', async () => {
		const user = userEvent.setup();
		mount();
		const input = await screen.findByRole('textbox', { name: 'Folder for the new installation' });
		vi.mocked(open).mockResolvedValue(null);
		await user.click(screen.getByRole('button', { name: /browse/i }));
		expect(input).toHaveValue('');

		await user.type(input, '  /typed  ');
		await user.tab();

		await vi.waitFor(() =>
			expect(rpc.payloads('plan_new_installation')).toContainEqual({
				source: '/steam/build',
				target: '/typed',
				spt_version: '5.0.0'
			})
		);
	});

	it('shows only the plan of the folder chosen last', async () => {
		const user = userEvent.setup();
		let answerFirst: () => void = () => {};
		mount();
		await screen.findByRole('radio', { name: /Fits/ });
		rpc.handle('plan_new_installation', (payload) => {
			const request = payload as PlanRequest;
			return request.target === '/first'
				? new Promise((resolve) => {
						answerFirst = () => resolve(plan(request, { problem: 'first', ready: false }));
					})
				: plan(request, { problem: 'second', ready: false });
		});
		await chooseTarget(user, '/first');
		await chooseTarget(user, '/second');
		expect(await screen.findByText('second')).toBeInTheDocument();

		answerFirst();
		await new Promise((resolve) => setTimeout(resolve, 0));

		expect(screen.getByText('second')).toBeInTheDocument();
		expect(screen.queryByText('first')).not.toBeInTheDocument();
	});
});

describe('while the creation runs', () => {
	it('shows the step, the percentage and the message', async () => {
		const user = userEvent.setup();
		const run = creation();
		mount();
		await start(user);

		run.progress('copy', 42.4, '36 of 85 GB');

		expect(await screen.findByText(/42%.*36 of 85 GB/)).toBeInTheDocument();
		expect(screen.getByText('Copy your game').closest('li')).toHaveAttribute(
			'aria-current',
			'step'
		);
		expect(rpc.payloads('create_new_installation')).toEqual([
			expect.objectContaining({ source: '/steam/build', target: '/new', spt_version: '5.0.0' })
		]);
		run.finish();
		await screen.findByRole('button', { name: /open/i });
	});

	it('cancels once, says that it can be continued, and continues with the same choices', async () => {
		const user = userEvent.setup();
		const run = creation();
		rpc.returns('cancel_new_installation', { message: 'Stopping after this file.' });
		mount();
		await start(user);

		await user.click(screen.getByRole('button', { name: 'Cancel' }));

		expect(await screen.findByText('Stopping after this file.')).toBeInTheDocument();
		expect(screen.getByRole('button', { name: /cancelling/i })).toBeDisabled();
		expect(rpc.payloads('cancel_new_installation')).toEqual([{ target: '/new' }]);

		run.fail(apiError('The creation was stopped.', 'INSTALLATION_CANCELLED'));
		expect(await screen.findByText('The creation was stopped.')).toBeInTheDocument();
		expect(screen.getByText(/choosing the same folder/)).toBeInTheDocument();

		await user.click(screen.getByRole('button', { name: 'Continue' }));

		await vi.waitFor(() => expect(rpc.payloads('create_new_installation')).toHaveLength(2));
		const [first, second] = rpc.payloads('create_new_installation') as CreateRequest[];
		expect({ ...second, operation_id: '' }).toEqual({ ...first, operation_id: '' });
		run.finish();
		await screen.findByRole('button', { name: /open/i });
	});

	it('keeps the run when the screen is left, and shows it instead of a second start', async () => {
		const user = userEvent.setup();
		const run = creation();
		const first = mount();
		await start(user);
		await user.click(screen.getByRole('button', { name: 'Leave it running' }));
		expect(first.closed()).toBe(1);
		first.unmount();
		run.progress('copy', 50, 'halfway');

		const second = mount();

		expect(screen.getByText(/50%.*halfway/)).toBeInTheDocument();
		expect(screen.queryByRole('button', { name: 'Create' })).not.toBeInTheDocument();
		run.finish();
		await user.click(await screen.findByRole('button', { name: /open/i }));
		expect(second.opened).toEqual(['/new']);
	});
});

describe('when the creation has ended', () => {
	it('shows the warnings and hands the new installation on once', async () => {
		const user = userEvent.setup();
		const run = creation();
		const screenProps = mount();
		await start(user);
		run.finish({ warnings: ['A file was left out.'] });

		expect(await screen.findByText('A file was left out.')).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: /open/i }));

		expect(screenProps.opened).toEqual(['/new']);
		expect(screen.queryByRole('button', { name: /open/i })).not.toBeInTheDocument();
	});

	it('can stay with the installation used now', async () => {
		const user = userEvent.setup();
		const run = creation();
		const screenProps = mount();
		await start(user);
		run.finish();

		await user.click(await screen.findByRole('button', { name: 'Not now' }));

		expect(screenProps.opened).toEqual([]);
		expect(screenProps.closed()).toBe(1);
	});

	it('shows why it failed and lets the player change the choices', async () => {
		const user = userEvent.setup();
		const run = creation();
		mount();
		await start(user);
		run.fail(apiError('The disk is full.', 'INSTALLATION_FAILED'));
		expect(await screen.findByRole('alert')).toHaveTextContent('The disk is full.');

		await user.click(screen.getByRole('button', { name: 'Change the choices' }));

		expect(
			await screen.findByRole('textbox', { name: 'Folder for the new installation' })
		).toHaveValue('/new');
		await vi.waitFor(() =>
			expect(screen.getByRole('button', { name: 'Create' })).toBeEnabled()
		);
	});

	it('comes back to the choices of a failed run on a screen opened later', async () => {
		const user = userEvent.setup();
		const run = creation();
		const first = mount();
		stub([STEAM, OLD], { ready: true });
		await user.selectOptions(
			await screen.findByRole('combobox', { name: 'SPT version' }),
			'4.1.2'
		);
		await start(user);
		first.unmount();
		run.fail(apiError('The disk is full.', 'INSTALLATION_FAILED'));
		mount();

		await user.click(await screen.findByRole('button', { name: 'Change the choices' }));

		await vi.waitFor(() =>
			expect(rpc.payloads('plan_new_installation').at(-1)).toEqual({
				source: '/steam/build',
				target: '/new',
				spt_version: '4.1.2'
			})
		);
		expect(screen.getByRole('radio', { name: /steam\/build/ })).toBeChecked();
	});

	it('comes back to a game that was picked by hand', async () => {
		const user = userEvent.setup();
		const run = creation();
		stub([]);
		const first = mount();
		const pick = await screen.findByRole('button', { name: /choose its folder/i });
		vi.mocked(open).mockResolvedValue('/picked/eft');
		await user.click(pick);
		await screen.findByRole('radio', { name: /picked\/eft/ });
		await start(user);
		run.fail(apiError('The disk is full.', 'INSTALLATION_FAILED'));
		await screen.findByText('The disk is full.');
		first.unmount();
		mount();

		await user.click(await screen.findByRole('button', { name: 'Change the choices' }));

		expect(await screen.findByRole('radio', { name: /picked\/eft/ })).toBeChecked();
	});

	it('offers the download page when Git is what is missing', async () => {
		const user = userEvent.setup();
		const run = creation();
		mount();
		await start(user);
		run.fail(apiError('Git is not installed.', 'GIT_MISSING'));

		await user.click(await screen.findByRole('button', { name: 'Download Git' }));

		expect(openUrl).toHaveBeenCalledWith('https://git-scm.com/downloads');
	});
});

describe('leaving before anything started', () => {
	it('says that an existing installation is never changed, and goes back', async () => {
		const user = userEvent.setup();
		const screenProps = mount();
		expect(
			screen.getByText(/installation you already have .* stays exactly as it is/)
		).toBeInTheDocument();

		await user.click(screen.getByRole('button', { name: 'Back' }));

		expect(screenProps.closed()).toBe(1);
	});
});
