import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react';
import { useQuery } from '@tanstack/react-query';
import { wrappedApi } from '../services/api';
import { useAuth } from '../contexts/AuthContext';
import { useAudioPlayer } from '../contexts/AudioPlayerContext';
import { useCascade } from '../hooks/useCascade';
import { useDelayedFlag } from '../hooks/useDelayedFlag';
import FadeImage from '../components/FadeImage';
import type { WrappedSummary } from '../types';

type Hue = 'sky' | 'green' | 'red' | 'indigo';

// Full class strings so Tailwind's scanner keeps them; matches the Stats key-metric tiles.
const HUE_SLIDE: Record<Hue, { card: string; number: string; label: string }> = {
  sky: {
    card: 'bg-gradient-to-br from-sky-50 to-sky-100 dark:border-[rgb(7_89_133/0.7)] dark:from-sky-950 dark:to-slate-900',
    number: 'text-sky-600',
    label: 'text-sky-800',
  },
  green: {
    card: 'bg-gradient-to-br from-green-50 to-green-100 dark:border-[rgb(22_101_52/0.7)] dark:from-green-950 dark:to-slate-900',
    number: 'text-green-600',
    label: 'text-green-800',
  },
  red: {
    card: 'bg-gradient-to-br from-red-50 to-red-100 dark:border-[rgb(153_27_27/0.7)] dark:from-red-950 dark:to-slate-900',
    number: 'text-red-600',
    label: 'text-red-800',
  },
  indigo: {
    card: 'bg-gradient-to-br from-indigo-50 to-indigo-100 dark:border-indigo-800/70 dark:from-indigo-950 dark:to-slate-900',
    number: 'text-indigo-600 dark:text-indigo-200',
    label: 'text-indigo-800 dark:text-indigo-100',
  },
};

const NEUTRAL_SLIDE = 'bg-surface border-gray-200';

const monthName = (month: number, style: 'long' | 'short' = 'long') =>
  new Date(Date.UTC(2000, month - 1, 1)).toLocaleString(undefined, { month: style, timeZone: 'UTC' });

function splitDuration(seconds: number): { value: string; unit: string } {
  const hours = seconds / 3600;
  if (hours >= 10) return { value: Math.round(hours).toLocaleString(), unit: 'hours' };
  if (hours >= 1) return { value: hours.toFixed(1), unit: hours.toFixed(1) === '1.0' ? 'hour' : 'hours' };
  const minutes = Math.round(seconds / 60);
  return { value: minutes.toLocaleString(), unit: minutes === 1 ? 'minute' : 'minutes' };
}

function formatClock(seconds: number): string {
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h) return h + 'h ' + m + 'm';
  return m ? m + 'm ' + s + 's' : s + 's';
}

function formatSpan(seconds: number): string {
  const hours = seconds / 3600;
  if (seconds < 60) return plural(Math.max(Math.round(seconds), 1), 'second');
  if (hours < 1) return plural(Math.round(seconds / 60), 'minute');
  if (hours < 48) return plural(Math.round(hours), 'hour');
  return plural(Math.round(hours / 24), 'day');
}

const formatUsd = (amount: number) =>
  amount.toLocaleString(undefined, { style: 'currency', currency: 'USD' });

// Monday-first weekday names in the viewer's locale.
const weekdayName = (day: number, style: 'long' | 'short' = 'long') =>
  new Date(Date.UTC(2024, 0, 1 + day)).toLocaleString(undefined, { weekday: style, timeZone: 'UTC' });

const hourLabel = (hour: number) =>
  new Date(Date.UTC(2024, 0, 1, hour)).toLocaleString(undefined, { hour: 'numeric', timeZone: 'UTC' });

/** Release counts per local hour of the week: index weekday * 24 + hour, Monday first. */
function localReleaseHours(releaseTimes: number[]): number[] {
  const buckets = new Array<number>(7 * 24).fill(0);
  for (const seconds of releaseTimes) {
    const local = new Date(seconds * 1000);
    buckets[((local.getDay() + 6) % 7) * 24 + local.getHours()] += 1;
  }
  return buckets;
}

const plural = (n: number, word: string) => n.toLocaleString() + ' ' + word + (n === 1 ? '' : 's');

function Artwork({ src, size, alt = '' }: { src: string | null; size: 'sm' | 'lg'; alt?: string }) {
  const box = size === 'lg' ? 'h-28 w-28 sm:h-32 sm:w-32' : 'h-10 w-10';
  if (!src) {
    return <div className={box + ' flex-shrink-0 rounded-md bg-gray-200'} aria-hidden="true" />;
  }
  return (
    <FadeImage
      src={src}
      alt={alt}
      loading="lazy"
      className={box + ' flex-shrink-0 rounded-md object-cover shadow-sm'}
    />
  );
}

interface Slide {
  key: string;
  hue: Hue | null;
  body: ReactNode;
}

function BigStat({ hue, value, unit, children }: { hue: Hue; value: string; unit?: string; children: ReactNode }) {
  const tone = HUE_SLIDE[hue];
  return (
    <>
      <div data-wrapped-item className={'text-6xl sm:text-7xl font-bold tabular-nums tracking-tight ' + tone.number}>
        {value}
        {unit && <span className="ml-2 text-2xl sm:text-3xl font-semibold">{unit}</span>}
      </div>
      <div data-wrapped-item className={'mt-3 text-base sm:text-lg font-medium text-balance ' + tone.label}>
        {children}
      </div>
    </>
  );
}

function Kicker({ children }: { children: ReactNode }) {
  return (
    <p data-wrapped-item className="text-xs font-semibold uppercase tracking-wider text-gray-600">
      {children}
    </p>
  );
}

function buildSlides(data: WrappedSummary, whose: string): Slide[] {
  const { totals } = data;
  const slides: Slide[] = [];

  slides.push({
    key: 'intro',
    hue: 'sky',
    body: (
      <>
        <Kicker>{whose} Podly Wrapped</Kicker>
        <div data-wrapped-item className="mt-4 text-6xl sm:text-7xl font-bold tabular-nums tracking-tight text-sky-600">
          {data.year}
        </div>
        <p data-wrapped-item className="mt-4 text-base sm:text-lg font-medium text-sky-800 text-balance">
          {plural(totals.episodes, 'episode')} cleaned up from {plural(totals.shows, 'show')}.
        </p>
      </>
    ),
  });

  if (totals.ad_free_seconds > 0) {
    const d = splitDuration(totals.ad_free_seconds);
    slides.push({
      key: 'ad-free',
      hue: 'green',
      body: (
        <>
          <Kicker>Listening time</Kicker>
          <div className="mt-4" />
          <BigStat hue="green" value={d.value} unit={d.unit}>
            of episodes, after Podly’s cuts.
          </BigStat>
        </>
      ),
    });
  }

  if (totals.ad_seconds_removed > 0) {
    const d = splitDuration(totals.ad_seconds_removed);
    slides.push({
      key: 'ads-removed',
      hue: 'red',
      body: (
        <>
          <Kicker>Ads cut</Kicker>
          <div className="mt-4" />
          <BigStat hue="red" value={d.value} unit={d.unit}>
            of ads cut across {plural(totals.ad_breaks_removed, 'ad break')}.
          </BigStat>
          <p data-wrapped-item className="mt-4 text-xs text-gray-600 text-balance">
            Estimated like each episode’s stats, from the {totals.episodes_with_cut_data.toLocaleString()} of{' '}
            {totals.episodes.toLocaleString()} episodes Podly processed.
          </p>
        </>
      ),
    });
  }

  const [topShow, ...otherShows] = data.top_shows;
  if (topShow) {
    slides.push({
      key: 'top-shows',
      hue: null,
      body: (
        <>
          <Kicker>Top show</Kicker>
          <div data-wrapped-item className="mt-4 flex flex-col items-center gap-3">
            <Artwork src={topShow.image_url} size="lg" />
            <div className="text-2xl font-semibold text-gray-900 text-balance">{topShow.title}</div>
            <div className="text-sm text-gray-600 tabular-nums">
              {plural(topShow.episodes, 'episode')}
              {topShow.downloads > 0 && <> · {plural(topShow.downloads, 'download')}</>}
            </div>
          </div>
          {otherShows.length > 0 && (
            <ol className="mt-6 w-full max-w-sm space-y-2 text-left">
              {otherShows.map((show, i) => (
                <li data-wrapped-item key={show.feed_id} className="flex items-center gap-3">
                  <span className="w-5 text-sm font-semibold tabular-nums text-gray-600">{i + 2}</span>
                  <Artwork src={show.image_url} size="sm" />
                  <span className="min-w-0 flex-1 truncate text-sm font-medium text-gray-900">{show.title}</span>
                  <span className="text-xs tabular-nums text-gray-600">{plural(show.episodes, 'episode')}</span>
                </li>
              ))}
            </ol>
          )}
        </>
      ),
    });
  }

  if (data.top_episodes.length) {
    slides.push({
      key: 'top-episodes',
      hue: null,
      body: (
        <>
          <Kicker>Most downloaded episodes</Kicker>
          <ol className="mt-5 w-full max-w-sm space-y-3 text-left">
            {data.top_episodes.map((ep, i) => (
              <li data-wrapped-item key={ep.guid} className="flex items-center gap-3">
                <span className="w-5 text-sm font-semibold tabular-nums text-gray-600">{i + 1}</span>
                <Artwork src={ep.image_url} size="sm" />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium text-gray-900">{ep.title}</div>
                  <div className="truncate text-xs text-gray-600">{ep.feed_title}</div>
                </div>
                <span className="text-xs tabular-nums text-gray-600">{ep.downloads.toLocaleString()}</span>
              </li>
            ))}
          </ol>
        </>
      ),
    });
  }

  if (data.marathon_episode) {
    const ep = data.marathon_episode;
    const d = splitDuration(ep.seconds);
    slides.push({
      key: 'marathon',
      hue: 'green',
      body: (
        <>
          <Kicker>Marathon episode</Kicker>
          <div data-wrapped-item className="mt-4">
            <Artwork src={ep.image_url} size="lg" />
          </div>
          <div className="mt-4" />
          <BigStat hue="green" value={d.value} unit={d.unit}>
            in one sitting: <span className="font-semibold">{ep.title}</span>
          </BigStat>
          <p data-wrapped-item className="mt-3 text-sm text-gray-600">{ep.feed_title}</p>
        </>
      ),
    });
  }

  const [topSponsor, ...otherSponsors] = data.sponsors;
  if (topSponsor) {
    slides.push({
      key: 'sponsors',
      hue: 'red',
      body: (
        <>
          <Kicker>Top sponsors</Kicker>
          <div data-wrapped-item className="mt-4 text-5xl sm:text-6xl font-bold tracking-tight text-red-600 text-balance">
            {topSponsor.name}
          </div>
          <p data-wrapped-item className="mt-3 text-base sm:text-lg font-medium text-red-800 text-balance">
            had ads in {plural(topSponsor.episodes, 'episode')}.
          </p>
          {otherSponsors.length > 0 && (
            <ol className="mt-6 w-full max-w-sm space-y-2 text-left">
              {otherSponsors.map((sponsor, i) => (
                <li data-wrapped-item key={sponsor.domain} className="flex items-baseline gap-3">
                  <span className="w-5 text-sm font-semibold tabular-nums text-red-800">{i + 2}</span>
                  <span className="min-w-0 flex-1 truncate text-sm font-medium text-gray-900">{sponsor.name}</span>
                  <span className="text-xs tabular-nums text-red-800">{plural(sponsor.episodes, 'episode')}</span>
                </li>
              ))}
            </ol>
          )}
          <p data-wrapped-item className="mt-5 text-xs text-gray-600">
            Matched by the web addresses read out in what Podly flagged as ads.
          </p>
        </>
      ),
    });
  }

  if (data.most_repeated_ad) {
    const ad = data.most_repeated_ad;
    slides.push({
      key: 'repeated-ad',
      hue: 'red',
      body: (
        <>
          <Kicker>Most repeated ad</Kicker>
          <blockquote data-wrapped-item className="mt-5 text-2xl sm:text-3xl font-semibold leading-snug text-red-800 text-balance">
            “{ad.text}”
          </blockquote>
          <div data-wrapped-item className="mt-6 text-5xl sm:text-6xl font-bold tabular-nums tracking-tight text-red-600">
            {ad.episodes.toLocaleString()}
          </div>
          <p data-wrapped-item className="mt-2 text-base font-medium text-red-800">
            episodes ran this exact line{ad.shows > 1 ? ', across ' + plural(ad.shows, 'show') : ''}.
          </p>
        </>
      ),
    });
  }

  if (data.longest_ad_break) {
    const brk = data.longest_ad_break;
    slides.push({
      key: 'longest-break',
      hue: 'red',
      body: (
        <>
          <Kicker>Longest ad break cut</Kicker>
          <div className="mt-4" />
          <BigStat hue="red" value={formatClock(brk.seconds)}>
            of ads in one go, gone from <span className="font-semibold">{brk.title}</span>
          </BigStat>
          <p data-wrapped-item className="mt-3 text-sm text-gray-600">
            {brk.feed_title} · starting at {formatClock(brk.starts_at)}
          </p>
        </>
      ),
    });
  }

  if (data.most_ad_heavy_show) {
    const show = data.most_ad_heavy_show;
    slides.push({
      key: 'ad-heavy',
      hue: 'red',
      body: (
        <>
          <Kicker>Most ad-heavy show</Kicker>
          <div data-wrapped-item className="mt-4">
            <Artwork src={show.image_url} size="lg" />
          </div>
          <div className="mt-4" />
          <BigStat hue="red" value={(show.ad_share * 100).toFixed(1) + '%'}>
            of <span className="font-semibold">{show.title}</span> was ads.
          </BigStat>
          <p data-wrapped-item className="mt-3 text-sm text-gray-600 tabular-nums">
            {formatClock(show.ad_seconds_removed)} cut across {plural(show.episodes, 'episode')}
          </p>
        </>
      ),
    });
  }

  if (data.busiest_month) {
    const peak = Math.max(...data.months.map((m) => m.episodes), 1);
    const busiest = data.months[data.busiest_month - 1];
    slides.push({
      key: 'months',
      hue: 'sky',
      body: (
        <>
          <Kicker>Busiest month</Kicker>
          <div data-wrapped-item className="mt-4 text-5xl sm:text-6xl font-bold tracking-tight text-sky-600">
            {monthName(data.busiest_month)}
          </div>
          <p data-wrapped-item className="mt-3 text-base font-medium text-sky-800">
            {plural(busiest.episodes, 'episode')} released and cleaned up.
          </p>
          <div
            data-wrapped-item
            className="mt-6 flex h-28 w-full max-w-sm items-end gap-1"
            role="img"
            aria-label={'Processed episodes by release month, peaking in ' + monthName(data.busiest_month)}
          >
            {data.months.map((m) => (
              <div key={m.month} className="flex h-full flex-1 flex-col items-center justify-end gap-1">
                <div
                  className={'w-full rounded-sm ' + (m.month === data.busiest_month ? 'bg-sky-500' : 'bg-sky-500/35')}
                  style={{ height: Math.max((m.episodes / peak) * 100, m.episodes ? 4 : 0) + '%' }}
                  title={monthName(m.month) + ': ' + plural(m.episodes, 'episode')}
                />
                <span className="text-[10px] text-sky-800" aria-hidden="true">{monthName(m.month, 'short').charAt(0)}</span>
              </div>
            ))}
          </div>
        </>
      ),
    });
  }

  const localHours = localReleaseHours(data.release_times);
  if (localHours.some((count) => count > 0)) {
    const byDay = [0, 1, 2, 3, 4, 5, 6].map((day) =>
      localHours.slice(day * 24, day * 24 + 24).reduce((sum, n) => sum + n, 0)
    );
    const topDay = byDay.indexOf(Math.max(...byDay));
    const topDayHours = localHours.slice(topDay * 24, topDay * 24 + 24);
    const topHour = topDayHours.indexOf(Math.max(...topDayHours));
    const dayPeak = Math.max(...byDay, 1);
    slides.push({
      key: 'drop-day',
      hue: 'sky',
      body: (
        <>
          <Kicker>Drop day</Kicker>
          <div data-wrapped-item className="mt-4 text-5xl sm:text-6xl font-bold tracking-tight text-sky-600">
            {weekdayName(topDay)}
          </div>
          <p data-wrapped-item className="mt-3 text-base font-medium text-sky-800 text-balance">
            is when your episodes land most, usually around {hourLabel(topHour)}.
          </p>
          <div
            data-wrapped-item
            className="mt-6 flex h-28 w-full max-w-xs items-end gap-2"
            role="img"
            aria-label={'Episode releases by weekday, peaking on ' + weekdayName(topDay)}
          >
            {byDay.map((count, day) => (
              <div key={day} className="flex h-full flex-1 flex-col items-center justify-end gap-1">
                <div
                  className={'w-full rounded-sm ' + (day === topDay ? 'bg-sky-500' : 'bg-sky-500/35')}
                  style={{ height: Math.max((count / dayPeak) * 100, count ? 4 : 0) + '%' }}
                  title={weekdayName(day) + ': ' + plural(count, 'episode')}
                />
                <span className="text-[10px] text-sky-800" aria-hidden="true">{weekdayName(day, 'short')}</span>
              </div>
            ))}
          </div>
          <p data-wrapped-item className="mt-4 text-xs text-gray-600">Release times shown in your time zone.</p>
        </>
      ),
    });
  }

  if (data.clockwork) {
    const { steadiest, most_erratic: erratic } = data.clockwork;
    slides.push({
      key: 'clockwork',
      hue: null,
      body: (
        <>
          <Kicker>Like clockwork</Kicker>
          <div data-wrapped-item className="mt-4 flex flex-col items-center gap-3">
            <Artwork src={steadiest.image_url} size="lg" />
            <div className="text-2xl font-semibold text-gray-900 text-balance">{steadiest.title}</div>
            <p className="text-sm text-gray-600 text-balance">
              A new episode every {formatSpan(steadiest.typical_gap_seconds)},{' '}
              {steadiest.typical_deviation_seconds === 0
                ? 'right on schedule every time.'
                : 'usually within ' + formatSpan(steadiest.typical_deviation_seconds) + ' of schedule.'}
            </p>
          </div>
          {erratic && (
            <div data-wrapped-item className="mt-6 flex w-full max-w-sm items-center gap-3 border-t border-gray-200 pt-4 text-left">
              <Artwork src={erratic.image_url} size="sm" />
              <p className="min-w-0 text-sm text-gray-600">
                Least predictable: <span className="font-medium text-gray-900">{erratic.title}</span>, anywhere from{' '}
                {erratic.shortest_gap_seconds < 60 ? 'back to back' : formatSpan(erratic.shortest_gap_seconds)} to{' '}
                {formatSpan(erratic.longest_gap_seconds)} between episodes.
              </p>
            </div>
          )}
        </>
      ),
    });
  }

  if (data.behind_the_scenes) {
    const bts = data.behind_the_scenes;
    const d = splitDuration(bts.processing_seconds);
    const adHours = totals.ad_seconds_removed / 3600;
    slides.push({
      key: 'behind-the-scenes',
      hue: 'indigo',
      body: (
        <>
          <Kicker>Behind the scenes</Kicker>
          <div className="mt-4" />
          <BigStat hue="indigo" value={d.value} unit={d.unit}>
            of processing across {plural(bts.jobs, 'job')} to clean up your year.
          </BigStat>
          {bts.cost_usd != null && (
            <p data-wrapped-item className="mt-4 text-sm text-indigo-800 dark:text-indigo-100 text-balance">
              {formatUsd(bts.cost_usd)} in model costs
              {adHours >= 1 && <>, about {formatUsd(bts.cost_usd / adHours)} per hour of ads cut</>}.
            </p>
          )}
          {bts.cost_usd != null && bts.model_calls != null && bts.priced_calls != null && bts.priced_calls < bts.model_calls && (
            <p data-wrapped-item className="mt-2 text-xs text-gray-600">
              From the {bts.priced_calls.toLocaleString()} of {bts.model_calls.toLocaleString()} model calls with a recorded cost.
            </p>
          )}
        </>
      ),
    });
  }

  slides.push({
    key: 'summary',
    hue: null,
    body: (
      <>
        <Kicker>{data.year} in short</Kicker>
        <dl className="mt-5 grid w-full max-w-sm grid-cols-2 gap-3 text-left">
          {[
            ['Episodes', totals.episodes.toLocaleString()],
            ['Shows', totals.shows.toLocaleString()],
            totals.downloads > 0
              ? ['Downloads', totals.downloads.toLocaleString()]
              : ['Busiest month', data.busiest_month ? monthName(data.busiest_month, 'short') : '–'],
            ['Ad breaks cut', totals.ad_breaks_removed.toLocaleString()],
            ['Ads cut', formatClock(totals.ad_seconds_removed)],
            ['Audio after cuts', formatClock(totals.ad_free_seconds)],
          ].map(([label, value]) => (
            <div data-wrapped-item key={label} className="rounded-lg border border-gray-200 bg-gray-50 p-3">
              <dt className="text-xs text-gray-600">{label}</dt>
              <dd className="mt-1 text-lg font-semibold tabular-nums text-gray-900">{value}</dd>
            </div>
          ))}
        </dl>
        {topShow && (
          <p data-wrapped-item className="mt-4 text-sm text-gray-600">
            Top show: <span className="font-medium text-gray-900">{topShow.title}</span>
          </p>
        )}
      </>
    ),
  });

  return slides;
}

export default function WrappedPage() {
  const { user, requireAuth } = useAuth();
  const { currentEpisode } = useAudioPlayer();
  const [year, setYear] = useState<number | undefined>(undefined);
  const [scopeUser, setScopeUser] = useState<string>('');
  const [index, setIndex] = useState(0);

  const { data, isLoading, isError } = useQuery({
    // The viewer is part of the key so a later sign-in never sees another account's cached summary.
    queryKey: ['wrapped', user?.id ?? 'anonymous', year ?? 'default', scopeUser],
    queryFn: () => wrappedApi.getWrapped({ year, user: scopeUser || undefined }),
    refetchOnWindowFocus: false,
  });
  const showSkeleton = useDelayedFlag(isLoading, 250);

  // Filters come from the last good response so they stay usable while a new
  // selection loads or after it fails.
  const lastData = useRef<WrappedSummary | undefined>(undefined);
  if (data) lastData.current = data;
  const filters = data ?? lastData.current;

  const dataKey = data ? data.year + ':' + (data.scope.user_id ?? 'all') : '';
  useEffect(() => setIndex(0), [dataKey]);

  const whose = useMemo(() => {
    if (!data) return '';
    if (data.scope.kind === 'all') return 'Everyone’s';
    if (!requireAuth || data.scope.user_id === user?.id) return 'Your';
    return (data.scope.username ?? 'Their') + '’s';
  }, [data, requireAuth, user?.id]);

  const slides = useMemo(
    () => (data && data.totals.episodes > 0 ? buildSlides(data, whose) : []),
    [data, whose]
  );
  const count = slides.length;
  const current = slides[Math.min(index, Math.max(count - 1, 0))];

  const go = useCallback(
    (delta: number) => setIndex((i) => Math.min(Math.max(i + delta, 0), Math.max(count - 1, 0))),
    [count]
  );

  // Scoped to the carousel so the arrows don't also seek the audio player,
  // which listens on the document.
  const onCarouselKey = (event: ReactKeyboardEvent) => {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
    event.preventDefault();
    event.stopPropagation();
    go(event.key === 'ArrowRight' ? 1 : -1);
  };

  const slideRef = useRef<HTMLDivElement>(null);
  useCascade(slideRef, {
    playKey: dataKey + ':' + (current?.key ?? ''),
    ready: Boolean(current),
    selector: '[data-wrapped-item]',
    pop: true,
  });

  const swipeStart = useRef<number | null>(null);

  const years = filters?.available_years ?? [];
  const yearOptions = filters && !years.includes(filters.year) ? [filters.year, ...years] : years;

  return (
    <div className={'mx-auto flex max-w-xl flex-col gap-4 ' + (currentEpisode ? 'pb-40 sm:pb-28' : 'pb-8')}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl sm:text-2xl font-semibold text-gray-900">Wrapped</h1>
        <div className="flex flex-wrap items-center gap-2">
          {filters?.users && (
            <label className="flex items-center gap-2 text-sm text-gray-700">
              <span className="sr-only">Whose Wrapped</span>
              <select
                className="input py-1.5"
                value={scopeUser || (filters.scope.kind === 'all' ? 'all' : String(filters.scope.user_id ?? ''))}
                onChange={(e) => setScopeUser(e.target.value)}
              >
                {filters.users.map((u) => (
                  <option key={u.id} value={String(u.id)}>{u.username}</option>
                ))}
                <option value="all">Everyone</option>
              </select>
            </label>
          )}
          {yearOptions.length > 0 && (
            <label className="flex items-center gap-2 text-sm text-gray-700">
              <span className="sr-only">Year</span>
              <select
                className="input py-1.5"
                value={year ?? filters?.year ?? ''}
                onChange={(e) => setYear(Number(e.target.value))}
              >
                {yearOptions.map((y) => (
                  <option key={y} value={y}>{y}</option>
                ))}
              </select>
            </label>
          )}
        </div>
      </div>

      {isError && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
          Couldn’t load your Wrapped. Try again in a moment.
        </div>
      )}

      {showSkeleton && (
        <div className="h-[34rem] animate-pulse rounded-xl border border-gray-200 bg-surface" aria-hidden="true" />
      )}

      {data && count === 0 && (
        <div className="rounded-xl border border-gray-200 bg-surface p-8 text-center">
          <h2 className="text-lg font-semibold text-gray-900">Nothing to wrap for {data.year} yet</h2>
          <p className="mt-2 text-sm text-gray-600">
            Episodes show up here once Podly processes ones released this year from a feed{' '}
            {data.scope.kind === 'all' ? 'on this server' : 'you subscribe to'}.
          </p>
        </div>
      )}

      {current && (
        <section
          aria-roledescription="carousel"
          aria-label={whose + ' Podly Wrapped ' + (data?.year ?? '')}
          onKeyDown={onCarouselKey}
        >
          <div
            className={
              'relative flex min-h-[34rem] touch-pan-y select-none flex-col items-center justify-center rounded-xl border p-6 sm:p-10 text-center shadow-sm ' +
              (current.hue ? 'border-transparent ' + HUE_SLIDE[current.hue].card : NEUTRAL_SLIDE)
            }
            aria-roledescription="slide"
            aria-label={'Slide ' + (index + 1) + ' of ' + count}
            aria-live="polite"
            onPointerDown={(e) => {
              swipeStart.current = e.clientX;
            }}
            onPointerUp={(e) => {
              if (swipeStart.current === null) return;
              const dx = e.clientX - swipeStart.current;
              swipeStart.current = null;
              if (Math.abs(dx) > 40) go(dx < 0 ? 1 : -1);
            }}
          >
            <div ref={slideRef} key={current.key} className="flex w-full flex-col items-center">
              {current.body}
            </div>
          </div>

          <div className="mt-4 flex items-center justify-between gap-3">
            <button type="button" className="btn btn-secondary" onClick={() => go(-1)} disabled={index === 0}>
              Back
            </button>
            <span className="text-sm tabular-nums text-gray-600 sm:hidden" aria-hidden="true">
              {index + 1} / {count}
            </span>
            <div className="hidden items-center gap-1.5 sm:flex">
              {slides.map((slide, i) => (
                <button
                  key={slide.key}
                  type="button"
                  className="p-1"
                  aria-label={'Go to slide ' + (i + 1)}
                  aria-current={i === index ? 'step' : undefined}
                  onClick={() => setIndex(i)}
                >
                  <span
                    className={'block h-1.5 rounded-full transition-all duration-200 ' + (i === index ? 'w-5 bg-gray-900' : 'w-1.5 bg-gray-300')}
                  />
                </button>
              ))}
            </div>
            {index < count - 1 ? (
              <button type="button" className="btn btn-primary" onClick={() => go(1)}>
                Next
              </button>
            ) : (
              <button type="button" className="btn btn-secondary" onClick={() => setIndex(0)}>
                Replay
              </button>
            )}
          </div>
          <p className="mt-3 text-center text-xs text-gray-600">
            Counts episodes released in {data?.year} that Podly processed. Download counts cover downloads from the web app only.
          </p>
        </section>
      )}
    </div>
  );
}
