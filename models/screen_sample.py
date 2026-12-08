"""Sample content: a full evening of made-up content for one event, to rehearse and preview the big screen.

Every record it creates carries ilri_sample = True. Erasing deletes those records only, with what hangs
off them (votes, poll answers, raffle draws, QR tokens), and nothing else. Sample attendees have
@sample.invalid emails (a reserved domain: nothing can be delivered there), are created checked in (no
confirmation email), and are never in the pool of a real raffle.
"""
import base64
import io
import random
from datetime import timedelta

from PIL import Image, ImageDraw, ImageFilter

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

SAMPLE_DOMAIN = 'sample.invalid'

# (name, department)
PEOPLE = [
    ('Grace Wanjiru', 'Animal and Human Health'), ('Daniel Otieno', 'Livestock Genetics'),
    ('Amina Hassan', 'Feed and Forage Development'), ('Samuel Kiprotich', 'Research Methods'),
    ('Esther Mwende', 'Finance'), ('Tesfaye Bekele', 'Policies, Institutions and Livelihoods'),
    ('Fatuma Ali', 'Human Resources'), ('Peter Njoroge', 'ICT'),
    ('Mercy Achieng', 'Communications and Knowledge Management'), ('Joseph Mutua', 'Facilities'),
    ('Hirut Alemu', 'Sustainable Livestock Systems'), ('Brian Ochieng', 'Biosciences'),
    ('Lucy Chebet', 'Procurement'), ('Kevin Kamau', 'Livestock Genetics'),
    ('Naomi Wairimu', 'Animal and Human Health'), ('Abebe Tadesse', 'Feed and Forage Development'),
    ('Ruth Nyambura', 'Director General\'s Office'), ('Collins Kibet', 'Security'),
    ('Janet Akinyi', 'Partnerships'), ('Moses Wekesa', 'Biosciences'),
    ('Sara Getachew', 'Research Methods'), ('Paul Mwangi', 'Transport'),
    ('Diana Atieno', 'Finance'), ('Isaac Rotich', 'Sustainable Livestock Systems'),
]

PROGRAMME = [
    (18.0, 18.75, 'Arrival and welcome drinks', 'Garden terrace', ''),
    (18.75, 19.25, 'Welcome remarks', 'Main tent', ''),
    (19.25, 20.25, 'Dinner is served', 'Main tent', 'Vegetarian and halal options at the buffet'),
    (20.25, 21.0, 'Long service awards', 'Main tent', ''),
    (21.0, 21.5, 'Raffle draw', 'Main tent', 'Keep your ticket QR handy'),
    (21.5, 21.75, 'Best dressed: the winners', 'Main tent', ''),
    (21.75, 23.5, 'Dancing', 'Dance floor', 'DJ until late'),
]

GREETINGS = [
    ('Karibu', 'Swahili', 'Welcome'), ('Akwaaba', 'Twi', 'Welcome'), ('Sawubona', 'Zulu', 'We see you'),
    ('Bienvenue', 'French', 'Welcome'), ('Selam', 'Amharic', 'Peace be with you'),
    ('Namaste', 'Hindi', 'I bow to you'), ('Mabuhay', 'Filipino', 'Long live'),
    ('Willkommen', 'German', 'Welcome'),
]

MILESTONES = [
    ('January', 'Kick-off retreat', 'Every team in one room, plans for the year on the wall.'),
    ('March', 'Field season begins', 'Teams out in the field across the region.'),
    ('May', 'Campus open day', 'Schools and neighbours through our labs and barns.'),
    ('July', 'Interns welcome', 'Our biggest intern cohort yet.'),
    ('September', 'Sports day', 'Finance won the tug of war. Again.'),
    ('November', 'Year-end review', 'What we learned, and what comes next.'),
]

PHOTO_CAPTIONS = ['First dance of the night', 'The finance team, dressed to impress', 'Sunset on the terrace',
                  'Best table in the house', 'Cheers to another year!', 'The dessert queue',
                  'Selfie with the DJ', 'Lab crew reunion']

THANKS = [
    'Thank you to the facilities team for keeping the campus running all year.',
    'Shout-out to ICT for rescuing my laptop three times this year!',
    'To my field team: you made every long drive worth it. Asante sana.',
    'Thanks HR for the smoothest onboarding I have ever had.',
    'Grateful to the drivers who got us everywhere safely.',
    'To the security team, thank you for the smiles every morning.',
    'Finance, thank you for your patience with my receipts.',
    'Big thanks to the organising committee for tonight!',
    'To the canteen staff: the Friday pilau is the best part of the week.',
    'Thank you to everyone who mentored the interns this year.',
]

CULTURES = ['Kikuyu', 'Kikuyu', 'Kikuyu', 'Luo', 'Luo', 'Kalenjin', 'Kalenjin', 'Amhara', 'Maasai',
            'Luhya', 'Luhya', 'Kamba', 'Oromo', 'Swahili']

SPOTLIGHTS = [
    (16, 'Ruth Nyambura', "Twenty years ago I came for a six-month contract. The people are why I stayed."),
    (3, 'Tesfaye Bekele', "Every season in the field teaches me something new about the farmers we serve."),
    (9, 'Esther Mwende', "Numbers tell stories too. I love being part of how we tell ours."),
]

POLL = ('Where should next year\'s staff party be?',
        ['On the campus lawn', 'A beach resort', 'A safari lodge', 'A rooftop in town'])

PRIZES = [('Weekend getaway for two', 'Two nights at a lakeside lodge'),
          ('43-inch smart TV', 'Delivered to your door'),
          ('Shopping voucher', 'KES 20,000 at a supermarket of your choice'),
          ('Gift hamper', 'Coffee, tea and treats')]

# (category, description, nominee indexes, votes per nominee, blurbs in display order)
CATEGORY = ('Best dressed', 'Who wore it best tonight?', [0, 4, 8, 13],
            [9, 6, 3, 2],  # 20 votes: one from each of the 20 other attendees
            ['Head-to-toe kitenge, matched to the last bead.', 'A gold gown that stopped the room.',
             'Proof that a suit can be fun.', 'Sharp, simple and impossible to miss.'])

# (years, name, headline, line, [(person index or None, free name, position, tribute, top)])
TIERS = [
    (25, '25 years', 'Twenty-five years with *ILRI*', 'A quarter of a century of service.', [
        (16, '', 'Executive Assistant',
         'The first to arrive and the last to leave, Ruth has kept the office running for a generation.', True),
    ]),
    (20, '20 years', 'Twenty years of *service*', 'Two decades of research, partnership and care.', [
        (None, 'Wilson Kariuki', 'Senior Technician', 'Wilson has looked after the herds through every season.', False),
        (9, '', 'Facilities Supervisor', 'Joseph knows every pipe, wire and key on campus.', False),
    ]),
    (15, '15 years', 'Fifteen years *together*', 'Fifteen years of making things work.', [
        (5, '', 'Scientist', 'Tesfaye has carried our work to farms across the region.', False),
        (None, 'Jane Muthoni', 'Lab Manager', 'Calm under pressure and generous with her time.', False),
        (12, '', 'Procurement Officer', 'Lucy finds anything, anywhere, on time.', False),
    ]),
    (10, '10 years', 'Ten years with *ILRI*', 'A decade of research, partnership and service.', [
        (4, '', 'Accountant', 'Esther balances the books and the team spirit.', False),
        (7, '', 'Systems Administrator', 'Peter keeps us online, and calm when we are not.', False),
        (None, 'Hassan Abdi', 'Driver', 'Hundreds of thousands of kilometres, not one missed meeting.', False),
        (18, '', 'Partnerships Officer', 'Janet builds bridges with partners everywhere.', False),
    ]),
]


# ------------------------------------------------------------ pictures

def _jpeg(image):
    out = io.BytesIO()
    image.convert('RGB').save(out, 'JPEG', quality=86)
    return base64.b64encode(out.getvalue())


def _party_photo(seed, size=(1600, 1066)):
    """A warm, out-of-focus 'party' picture: a gradient and soft light circles."""
    rnd = random.Random(seed)
    palettes = [((122, 28, 46), (217, 164, 65)), ((30, 60, 72), (217, 164, 65)), ((58, 34, 64), (235, 120, 80)),
                ((20, 40, 60), (120, 180, 200)), ((90, 30, 30), (250, 200, 120))]
    top, bottom = palettes[seed % len(palettes)]
    w, h = size
    image = Image.new('RGB', size)
    draw = ImageDraw.Draw(image)
    for y in range(h):
        t = y / h
        draw.line([(0, y), (w, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    glow = Image.new('RGBA', size, (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    for _i in range(38):
        r = rnd.randint(20, 120)
        x, y = rnd.randint(0, w), rnd.randint(0, h)
        colour = rnd.choice([(255, 220, 150), (255, 180, 120), (255, 255, 230), (200, 230, 255)])
        gdraw.ellipse([x - r, y - r, x + r, y + r], fill=colour + (rnd.randint(40, 110),))
    glow = glow.filter(ImageFilter.GaussianBlur(14))
    image.paste(glow, (0, 0), glow)
    return _jpeg(image)


def _portrait(seed, size=(900, 1100)):
    """A plain studio-style placeholder portrait: a silhouette on a soft background."""
    rnd = random.Random(seed)
    backgrounds = [(214, 196, 170), (190, 205, 200), (205, 190, 200), (220, 205, 180), (185, 195, 215)]
    skins = [(92, 60, 44), (120, 80, 56), (70, 46, 34), (140, 98, 70), (104, 70, 50)]
    clothes = [(122, 28, 46), (30, 60, 72), (40, 40, 40), (180, 130, 40), (60, 90, 60)]
    w, h = size
    image = Image.new('RGB', size, backgrounds[seed % len(backgrounds)])
    draw = ImageDraw.Draw(image)
    skin = skins[rnd.randrange(len(skins))]
    draw.ellipse([w * .18, h * .62, w * .82, h * 1.25], fill=clothes[rnd.randrange(len(clothes))])
    draw.rectangle([w * .43, h * .5, w * .57, h * .68], fill=skin)
    draw.ellipse([w * .3, h * .18, w * .7, h * .6], fill=skin)
    image = image.filter(ImageFilter.GaussianBlur(2))
    return _jpeg(image)


class IlriSampleMixin(models.AbstractModel):
    """The flag on every record sample content creates."""
    _name = 'ilri.sample.mixin'
    _description = 'Sample content flag'

    ilri_sample = fields.Boolean('Sample', copy=False, index='btree_not_null',
                                 help="Made by 'Load sample content': 'Erase sample content' deletes it.")


SAMPLE_MODELS = ['event.registration', 'event.screen.post', 'event.programme.item', 'event.screen.greeting',
                 'event.screen.milestone', 'event.screen.spotlight', 'event.poll', 'event.raffle',
                 'event.vote.category', 'event.service.tier', 'event.service.honoree']


class EventRegistration(models.Model):
    _name = 'event.registration'
    _inherit = ['event.registration', 'ilri.sample.mixin']


class EventScreenPost(models.Model):
    _name = 'event.screen.post'
    _inherit = ['event.screen.post', 'ilri.sample.mixin']


class EventProgrammeItem(models.Model):
    _name = 'event.programme.item'
    _inherit = ['event.programme.item', 'ilri.sample.mixin']


class EventScreenGreeting(models.Model):
    _name = 'event.screen.greeting'
    _inherit = ['event.screen.greeting', 'ilri.sample.mixin']


class EventScreenMilestone(models.Model):
    _name = 'event.screen.milestone'
    _inherit = ['event.screen.milestone', 'ilri.sample.mixin']


class EventScreenSpotlight(models.Model):
    _name = 'event.screen.spotlight'
    _inherit = ['event.screen.spotlight', 'ilri.sample.mixin']


class EventPoll(models.Model):
    _name = 'event.poll'
    _inherit = ['event.poll', 'ilri.sample.mixin']


class EventRaffle(models.Model):
    _name = 'event.raffle'
    _inherit = ['event.raffle', 'ilri.sample.mixin']

    def _ilri_pool_params(self):
        return dict(super()._ilri_pool_params(), sample=self.ilri_sample)

    @api.model
    def _ilri_pool_search(self, event, params, drawn):
        """Sample attendees win sample raffles only; real attendees never win a sample raffle."""
        pool = super()._ilri_pool_search(event, params, drawn)
        sample = bool(params.get('sample'))
        return pool.filtered(lambda r: r.ilri_sample == sample)


class EventVoteCategory(models.Model):
    _name = 'event.vote.category'
    _inherit = ['event.vote.category', 'ilri.sample.mixin']


class EventServiceTier(models.Model):
    _name = 'event.service.tier'
    _inherit = ['event.service.tier', 'ilri.sample.mixin']


class EventServiceHonoree(models.Model):
    _name = 'event.service.honoree'
    _inherit = ['event.service.honoree', 'ilri.sample.mixin']


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_sample_count = fields.Integer('Sample records', compute='_compute_ilri_sample_count')

    def _compute_ilri_sample_count(self):
        for event in self:
            event.ilri_sample_count = sum(
                self.env[model].sudo().search_count([('event_id', '=', event.id), ('ilri_sample', '=', True)])
                for model in SAMPLE_MODELS) if event.id else 0

    def _ilri_sample_check(self):
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can load or erase sample content."))

    # ------------------------------------------------------------ load

    def action_ilri_sample_load(self):
        """Erase any earlier sample content of the event, then load a fresh set."""
        self._ilri_sample_check()
        for event in self:
            event._ilri_sample_erase()
            event.sudo()._ilri_sample_load()
            event._ilri_screen_touch()
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'warning', 'sticky': True, 'title': _("Sample content loaded"),
            'message': _("Rehearse with it, then erase it before the event: sample attendees count in the "
                         "numbers and in 'Open to everyone' votes."),
            'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def _ilri_sample_load(self):
        self.ensure_one()
        env = self.env
        event = self
        rnd = random.Random(event.id)
        sample = {'ilri_sample': True}
        start = event.date_begin or fields.Datetime.now()

        # attendees: checked in (state done) so no confirmation email goes out
        regs = env['event.registration'].with_context(mail_notrack=True, tracking_disable=True).create([
            dict(sample, event_id=event.id, name=name, department=department, state='done',
                 email='%s@%s' % (name.lower().replace(' ', '.').replace("'", ''), SAMPLE_DOMAIN))
            for name, department in PEOPLE])

        env['event.programme.item'].create([
            dict(sample, event_id=event.id, sequence=i, time_start=s, time_end=e, name=n, location=loc, note=note)
            for i, (s, e, n, loc, note) in enumerate(PROGRAMME)])
        env['event.screen.greeting'].create([
            dict(sample, event_id=event.id, sequence=i, word=w, language=lang, meaning=m)
            for i, (w, lang, m) in enumerate(GREETINGS)])
        env['event.screen.milestone'].create([
            dict(sample, event_id=event.id, sequence=i, month=mo, name=n, description=d)
            for i, (mo, n, d) in enumerate(MILESTONES)])
        env['event.screen.spotlight'].create([
            dict(sample, event_id=event.id, sequence=i, registration_id=regs[idx].id, department=regs[idx].department,
                 image=_portrait(idx), quote=quote, years_at_ilri=[20, 7, 10][i], colleague_approved=True)
            for i, (idx, _name, quote) in enumerate(SPOTLIGHTS)])

        # attendee posts, approved
        now = fields.Datetime.now()
        approved = dict(sample, state='approved', approved_by=env.user.id, approved_at=now)
        posts = [dict(approved, event_id=event.id, kind='photo', registration_id=regs[i * 3 % len(regs)].id,
                      image=_party_photo(i), text=caption) for i, caption in enumerate(PHOTO_CAPTIONS)]
        posts += [dict(approved, event_id=event.id, kind='message', registration_id=regs[(i * 5 + 1) % len(regs)].id,
                       text=text) for i, text in enumerate(THANKS)]
        posts += [dict(approved, event_id=event.id, kind='culture', registration_id=regs[i % len(regs)].id,
                       text=culture) for i, culture in enumerate(CULTURES)]
        env['event.screen.post'].create(posts)

        # a live poll with answers
        question, options = POLL
        poll = env['event.poll'].create(dict(sample, event_id=event.id, question=question, option_ids=[
            (0, 0, {'sequence': i, 'name': name}) for i, name in enumerate(options)]))
        poll.state = 'open'
        weights = [5, 8, 6, 3]
        env['event.poll.answer'].create([
            {'poll_id': poll.id, 'registration_id': reg.id,
             'option_id': rnd.choices(poll.option_ids.sorted('sequence').ids, weights)[0]}
            for reg in regs[:20]])

        # a raffle ready to draw, among sample attendees only
        env['event.raffle'].create(dict(
            sample, event_id=event.id, name='Grand raffle', state='ready', draw_at=start + timedelta(hours=3),
            prize_ids=[(0, 0, {'sequence': i + 1, 'name': name, 'description': description})
                       for i, (name, description) in enumerate(PRIZES)]))

        # a closed vote, ready to present: nominees with photos (one without), blurbs and votes
        name, description, picks, counts, blurbs = CATEGORY
        category = env['event.vote.category'].create(dict(
            sample, event_id=event.id, name=name, description=description, show_photos=True,
            nominee_ids=[(6, 0, [regs[i].id for i in picks])]))
        lines = category._ilri_nominee_lines()
        for n, (index, blurb) in enumerate(zip(picks, blurbs)):
            vals = {'sequence': n, 'blurb': blurb}
            if n != len(picks) - 1:  # the last one shows the initials fallback
                vals['photo'] = _portrait(100 + index)
            lines[regs[index].id].write(vals)
        voters = iter(regs - regs.browse([regs[i].id for i in picks]))  # one vote each
        env['event.vote'].create([
            {'category_id': category.id, 'voter_registration_id': next(voters).id,
             'nominee_registration_id': regs[index].id}
            for index, count in zip(picks, counts) for _i in range(count)])
        category.state = 'closed'

        # long service awards
        year = event._ilri_event_year()
        # the event's own top honoree, if it has one, keeps the title (one per event)
        has_top = bool(env['event.service.honoree'].search_count(
            [('event_id', '=', event.id), ('is_top_honoree', '=', True)]))
        for t, (years, tier_name, headline, line, honorees) in enumerate(TIERS):
            tier = env['event.service.tier'].create(dict(
                sample, event_id=event.id, sequence=t, name=tier_name, years=years, headline=headline, line=line))
            vals_list = []
            for h, (index, free_name, position, tribute, top) in enumerate(honorees):
                vals = dict(sample, tier_id=tier.id, sequence=h, position=position, start_year=year - years,
                            tribute=tribute, is_top_honoree=top and not has_top,
                            consent_to_display=True)
                if index is None:
                    vals.update(name=free_name, department='Research Support')
                else:
                    vals['registration_id'] = regs[index].id
                if h % 2 == 0:
                    vals['photo'] = _portrait(200 + t * 10 + h)
                vals_list.append(vals)
            env['event.service.honoree'].create(vals_list)

    # ------------------------------------------------------------ erase

    def action_ilri_sample_erase(self):
        self._ilri_sample_check()
        for event in self:
            event._ilri_sample_erase()
            event._ilri_screen_touch()
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'title': _("Sample content erased"),
            'message': _("Only sample records were deleted: your own content is untouched."),
            'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def _ilri_sample_erase(self):
        """Delete the event's sample records, and only those."""
        self.ensure_one()
        env = self.sudo().env
        domain = [('event_id', '=', self.id), ('ilri_sample', '=', True)]
        found = {model: env[model].sudo().search(domain) for model in SAMPLE_MODELS}
        if not any(found.values()):
            return
        # the screen must not keep pointing at a record that is about to go
        event = self.sudo()
        parsed = event._ilri_screen_parse()
        gone = {'vote': found['event.vote.category'].ids, 'raffle': found['event.raffle'].ids}
        if (parsed['kind'] in gone and parsed['id'] in gone[parsed['kind']]) or \
                (parsed['kind'] == 'service' and found['event.service.tier']):
            event._ilri_screen_set('idle')

        categories = found['event.vote.category']
        regs = found['event.registration']
        # votes are final everywhere else: here they go with the sample categories and attendees
        env['event.vote'].sudo().search(['|', '|', ('category_id', 'in', categories.ids),
                                         ('voter_registration_id', 'in', regs.ids),
                                         ('nominee_registration_id', 'in', regs.ids)]).unlink()
        env['event.vote.log'].sudo().search([('category_id', 'in', categories.ids)]).unlink()
        categories.unlink()
        # raffle draws are an audit trail: only the sample raffles' draws (and any of a sample attendee) go
        env['event.raffle.draw'].sudo().with_context(ilri_delete_event_data=True).search(
            ['|', ('raffle_id', 'in', found['event.raffle'].ids), ('registration_id', 'in', regs.ids)]).unlink()
        found['event.raffle'].unlink()
        for model in ('event.service.honoree', 'event.service.tier', 'event.poll', 'event.screen.post',
                      'event.screen.spotlight', 'event.screen.milestone', 'event.screen.greeting',
                      'event.programme.item'):
            found[model].exists().unlink()
        regs.unlink()
