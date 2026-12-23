"""Test dei filtri di qualita' sui commenti AI (GramAddict/core/ai_comment.py).

Tutti i casi vengono dai log reali (1971 commenti generati tra giugno e
settembre 2026): il modello non vede la foto e su caption vuote o fatte di
sole emoji inventava dettagli fisici; il ragionamento interno dei modelli
reasoning mangiava i token e uscivano frammenti; a volte si rivolgeva a
"Mattia", cioe' a chi scrive.
"""
from GramAddict.core.ai_comment import (
    caption_is_usable,
    caption_skip_reason,
    clean_caption,
    comment_is_acceptable,
)


# --- clean_caption -----------------------------------------------------------
def test_toglie_il_more_di_instagram():
    assert clean_caption("Quasi avevo dimenticato l'emozione del 2 tempi 💥🚀… more") == (
        "Quasi avevo dimenticato l'emozione del 2 tempi 💥🚀…"
    )
    assert clean_caption("Installing some new good habits... ✨... more") == (
        "Installing some new good habits... ✨…"
    )


def test_caption_tagliata_perde_la_parola_mozzata_e_finisce_coi_puntini():
    # 18-20/12: il bot legge solo l'anteprima (mai oltre 98 caratteri) e il
    # modello commentava il taglio: "Manca solo l'ultima parola per chiudere
    # la frase", "Quando il 'for' e' piu' corto..." (da "forza" mozzato).
    assert clean_caption(
        "La mia filosofia lavorativa con voi, che mi affidate ogni giorno il vostro te… more"
    ) == "La mia filosofia lavorativa con voi, che mi affidate ogni giorno il vostro…"
    assert clean_caption("Un percorso che non si basa sul controllo, né sulla for… altro") == (
        "Un percorso che non si basa sul controllo, né sulla…"
    )
    # chiamata due volte (interaction e generate_comment): il risultato non cambia
    assert clean_caption(clean_caption("Allenamento glutei in quaranta min… more")) == (
        "Allenamento glutei in quaranta…"
    )


def test_toglie_handle_del_poster_anche_se_diverso_dal_target():
    # post in collaborazione: il primo autore non e' il target
    assert clean_caption(
        "gastronomiadaluciano_udine Carote, pomodoro, zucchine", target_username="altro"
    ) == "Carote, pomodoro, zucchine"
    assert clean_caption("tkd.drago.jesolo Taekwondo Drago Jesolo ❤️… more") == (
        "Taekwondo Drago Jesolo ❤️…"
    )
    assert clean_caption("@marco.rossi_pt Nuovo blocco") == "Nuovo blocco"


def test_toglie_il_target_username_anche_senza_punti_o_cifre():
    assert clean_caption("frankdellisola Non sei mai solo in palestra.", "frankdellisola") == (
        "Non sei mai solo in palestra."
    )


def test_non_tocca_parole_italiane_minuscole():
    # "buongiorno", "ciao", "slow" hanno la forma di un handle ma non hanno . _ o cifre
    assert clean_caption("buongiorno Roma") == "buongiorno Roma"
    assert clean_caption("ciao a tutti") == "ciao a tutti"
    assert clean_caption("Slow life 💫") == "Slow life 💫"


def test_caption_vuota_o_none():
    assert clean_caption(None) == ""
    assert clean_caption("   ") == ""


# --- caption_is_usable -------------------------------------------------------
def test_caption_vuota_o_solo_emoji_non_e_usabile():
    for c in ["", "☃️☃️", "🥰❤️", "🩷", "<3", "🔰🔰", "#gym"]:
        assert not caption_is_usable(c), c


def test_caption_troppo_corta_non_e_usabile():
    for c in ["Mare", "MIA🏝️", "Dulcis in", "Slow life 💫"]:
        assert not caption_is_usable(c), c


def test_caption_con_testo_vero_e_usabile():
    for c in [
        "Mare = parole crociate",  # 3 parole vere: il modello ha qualcosa
        "Ultimo tramonto a Lisbona prima di tornare",
        "Check a 6 settimane dalla gara",
        "#Ottobrata #arezzo #domeniche #Italia",  # 4 hashtag "parlanti"
        "Deseando volver a subir a ese escenario",
    ]:
        assert caption_is_usable(c), c


def test_alfabeto_non_latino_si_salta():
    # il modello ne indovina il senso e in italiano esce una frase a caso
    # (nel banco: "чуть было не было" -> "Quasi scappato, che sollievo.")
    assert caption_skip_reason("чуть было не было") == "alfabeto non latino"
    assert caption_skip_reason("#اغاني#عراقية") == "alfabeto non latino"
    # un nome straniero dentro una frase italiana va benissimo
    assert caption_is_usable("Ultimo giorno a Санкт-Петербург, città incredibile")


def test_soli_hashtag_generici_si_saltano():
    # i commenti piu' generici del banco venivano da caption di soli hashtag
    assert caption_skip_reason("#gym #bodybuilding #workout") == "solo hashtag generici"
    assert caption_skip_reason("#love#family#relax") == "solo hashtag generici"
    assert caption_skip_reason("#instamood #instamoment #photo #my") == "solo hashtag generici"
    # ma 3+ hashtag "parlanti" danno un tema concreto
    assert caption_is_usable("#Ottobrata #arezzo #domeniche #Italia")
    # e basta una parola fuori dagli hashtag per tornare alla regola normale
    assert caption_is_usable("Domenica ad Arezzo #gym #love")


def test_account_roberto_richiede_didascalia_e_non_soli_hashtag():
    assert caption_skip_reason("#Ottobrata #arezzo #domeniche #Italia", require_caption_text=True)
    assert caption_skip_reason("#Ottobrata #arezzo #domeniche #Italia") is None
    assert caption_skip_reason("Bellissimo#allenamento#bodybuilding#fitness", require_caption_text=True)
    assert caption_skip_reason("Allenamento gambe intenso #fitness", require_caption_text=True) is None


def test_post_pubblicitari_si_saltano():
    for c in [
        "Ultimi 3 posti per il percorso online di ottobre. Scrivimi METODO in DM 📩",
        "Nuova whey al pistacchio disponibile, codice ROB15 per lo sconto 💚",
        "Iscrizioni aperte per il corso di settembre, link in bio",
    ]:
        assert caption_skip_reason(c) == "post pubblicitario (vendita/sconto/DM)", c
    # parlare di un prezzo o di un negozio in un racconto non e' pubblicita'
    assert caption_is_usable("Pizza del sabato sera dentro le calorie, 800 kcal e zero sensi di colpa")
    assert caption_is_usable("Nuovi orari da lunedì: apertura alle 6 e chiusura alle 23, vi aspettiamo in Corso Buenos Aires")


def test_post_pubblicitari_in_inglese_si_saltano():
    # 23/12: "The 50% discount on the Fundamentals Program is a solid hook"
    for c in [
        "If you're looking for a plan, my Fundamentals Program is 50% off this week",
        "Get a 30% discount on all my programs until Sunday",
        "All programs are discounted for the holidays",
        "Our Black Friday sale ends tonight, don't miss it",
        "Use code ARMS at checkout and start training today",
        "New program is live, link in my bio",
        "DM me to start your coaching journey",
    ]:
        assert caption_skip_reason(c) == "post pubblicitario (vendita/sconto/DM)", c
    # il discount e' un supermercato e il sale sta in cucina
    assert caption_is_usable("La spesa proteica al discount con 30 euro a settimana")
    assert caption_is_usable("Un pizzico di sale rosa prima di allenarsi cambia il pump")
    assert caption_is_usable("I trained my arms every day for 30 days and measured my gains")


def test_temi_adult_si_saltano():
    assert caption_skip_reason("Sempre disponibile 🔥💋H24🔥 #uominibelli") == "tema adult/escort"
    assert caption_skip_reason("Link in bio, onlyfans aperto") == "tema adult/escort"
    assert caption_is_usable("Aperti h 9-20, chiusi la domenica, vi aspettiamo")


def test_min_words_configurabile():
    assert caption_is_usable("Mare = parole crociate", min_words=3)
    assert not caption_is_usable("Mare = parole crociate", min_words=4)
    assert caption_is_usable("", min_words=0)


# --- comment_is_acceptable ---------------------------------------------------
def test_frammenti_reali_dei_log_vengono_scartati():
    # sui 138 frammenti dei log questo filtro ne prende 123 con zero falsi
    # positivi. I troncati a meta' parola ("Bel percorso di ricom", "Una buona t")
    # non sono distinguibili senza dizionario: li chiude lo Space controllando
    # finish_reason == "length" (vedi ig-comment-space/app.py).
    for c in ["Bello il", "Benvenuto nel", "Ottima intensità per", "Ottima", "Ottima densità", "In effetti non"]:
        ok, why = comment_is_acceptable(c)
        assert not ok, c
        assert why


def test_scarta_frammento_con_punto_dallo_screenshot():
    ok, why = comment_is_acceptable('Che emozione vedere la “Ginnastichina” approdata su.')
    assert not ok and "frammento" in why


def test_non_scarta_avverbi_e_commenti_completi_con_punteggiatura():
    for comment in ["Questo esercizio mi ha sorpreso molto.", "Il video spiega bene come fare.",
                    "Keep going on.", "Una storia speciale, da ricordare sempre."]:
        assert comment_is_acceptable(comment, language="auto")[0], comment


def test_scarta_commento_generico_sulla_piattaforma_dallo_screenshot():
    ok, why = comment_is_acceptable("Interessante l’arrivo della Ginnastichina su questa piattaforma.")
    assert not ok and "generico" in why
    assert comment_is_acceptable("Interessante come hai gestito il recupero dopo la gara.")[0]


def test_commento_completo_passa():
    for c in [
        "Il tiramisù della nonna con sei uova non si discute.",
        "Quattordici pastel de nata in una settimana a Lisbona sono un record rispettabile",
        "Bruno ha già capito chi comanda sul divano",
    ]:
        ok, why = comment_is_acceptable(c)
        assert ok, (c, why)


def test_commento_che_finisce_senza_punto_ma_con_parola_piena_passa():
    ok, _ = comment_is_acceptable("Che squadra siete diventati in questo anno di Hyrox")
    assert ok


def test_commento_che_nomina_chi_scrive_viene_scartato():
    ok, why = comment_is_acceptable("Le abitudini sono tutto in prep, continua così Mattia", author_name="Mattia")
    assert not ok and "Mattia" in why
    # senza author_name configurato non si puo' sapere: passa
    ok, _ = comment_is_acceptable("Le abitudini sono tutto in prep, continua così Mattia")
    assert ok


def test_nome_dentro_altra_parola_non_scatta():
    ok, _ = comment_is_acceptable("La mattinata in valle deve essere stata rigenerante", author_name="Mattia")
    assert ok


# --- post-filtri consigliati dal panel di giudici -----------------------------
def test_scarta_commento_che_ricopia_la_caption():
    cap = "Ultimo tramonto a Lisbona prima di tornare. Pastel de nata numero 14 della settimana, zero rimpianti"
    ok, why = comment_is_acceptable(
        "Ultimo tramonto a Lisbona prima di tornare, che invidia.", caption=cap
    )
    assert not ok and "ricopia" in why
    # riprendere UNA parola o due va bene
    ok, _ = comment_is_acceptable("Quattordici pastel de nata sono un record rispettabile.", caption=cap)
    assert ok


def test_scarta_prima_persona():
    for c in ["Adoro l'idea di nuove abitudini, sembra un ottimo percorso.", "Per me il tiramisù è il dolce perfetto."]:
        ok, why = comment_is_acceptable(c)
        assert not ok and why == "prima persona", c


def test_scarta_handle_e_attacco_quel():
    ok, why = comment_is_acceptable("Stasera @thv ha cambiato ruolo guardando @gr.")
    assert not ok and "@" in why
    ok, why = comment_is_acceptable("Quel tramonto rosato rende tutto più bello.")
    assert not ok and "Quel" in why
    # "quel" a meta' frase non e' un tic da bot
    ok, _ = comment_is_acceptable("Con quel caffè lungo il tiramisù viene meglio.")
    assert ok


def test_scarta_commento_troppo_lungo():
    long = " ".join(["parola"] * 23) + "."
    ok, why = comment_is_acceptable(long)
    assert not ok and "troppo lungo" in why


def test_scarta_inglese_e_domande():
    # i modelli di riserva della cascata (qwen) li producono anche con language=Italian
    ok, why = comment_is_acceptable("Lifting 300 kg in a single day is intense.")
    assert not ok and "inglese" in why
    ok, why = comment_is_acceptable("Ottobre ad Arezzo porta un'aria diversa, ti invecchia?")
    assert not ok and "domanda" in why
    # parole inglesi prese in prestito dentro una frase italiana passano
    ok, _ = comment_is_acceptable("Impressionante il tuo 225lb snatch, speriamo in altri record presto.")
    assert ok
    # con language auto/English il commento inglese e' quello giusto
    ok, _ = comment_is_acceptable("Lifting 300 kg in a single day is intense.", language="auto")
    assert ok
    ok, _ = comment_is_acceptable("Lifting 300 kg in a single day is intense.", language="English")
    assert ok


def test_prima_persona_solo_se_autoreferenziale():
    # "penso a te" su un post di malattia e' il commento giusto
    ok, _ = comment_is_acceptable("Ti abbraccio forte e penso a te in questi giorni duri")
    assert ok
    ok, why = comment_is_acceptable("Anche io ho fatto la stessa gara, per me è stata durissima.")
    assert not ok and why == "prima persona"


def test_polish_toglie_davvero():
    from GramAddict.core.ai_comment import polish_comment
    assert polish_comment("Una palestra così fa davvero la differenza.") == "Una palestra così fa la differenza."
    assert polish_comment("Il pensiero spinge davvero , tienilo vivo.") == "Il pensiero spinge, tienilo vivo."


def test_hint_per_chiamata_ha_la_variazione():
    from GramAddict.core.ai_comment import build_hint_for_call, _VARIATIONS
    h = build_hint_for_call("BASE")
    assert h.startswith("BASE")
    assert any(h == "BASE" or h == f"BASE {v}" for v in _VARIATIONS)


# --- difetti dei commenti pubblicati il 16-20/12 -----------------------------
def test_scarta_i_commenti_sulla_caption_invece_che_sul_contenuto():
    for c in [
        "Manca solo l'ultima parola per chiudere la frase, ma il resto è già chiaro.",
        "Manca la parte finale, ma il tentativo di sintesi fa già la differenza.",
        "Riconosco l’entusiasmo del tuo “Daddy” nella caption.",
        "Indica il bicipite come risposta al tuo quiz.",
        "Interessante aprire il reel con un racconto personale.",
    ]:
        assert not comment_is_acceptable(c)[0], c


def test_scarta_l_attacco_in_prima_persona_senza_pronome():
    # "Capisco" apriva un commento su sei di rb.coach
    for c in [
        "Capisco la paura di ingrossare le gambe.",
        "Riconosco quel punto sugli errori comuni dei trainer.",
        "Apprezzo l'idea della lat machine a un braccio.",
        "Ricordo l’atmosfera elettrica di BCN 2026.",
        "Allenamento serio, auguro risultati veri a chi lo segue.",
    ]:
        assert not comment_is_acceptable(c)[0], c


def test_scarta_il_secondo_periodo_attaccato():
    for c in [
        "45 minuti intensi, ottimo ritmo. Buon sviluppo dei glutei.",
        "Portare a casa la soddisfazione di aver concluso tutto. Buon riposo dopo l'allenamento.",
    ]:
        assert not comment_is_acceptable(c)[0], c


def test_scarta_le_parole_vietate_dall_hint():
    from GramAddict.core.ai_comment import banned_words
    hint = "Tono diretto. Vietati: ragazzi, amici; costanza, percorso; top, continua così. Frase completa."
    vietate = banned_words(hint)
    assert vietate == ["ragazzi", "amici", "costanza", "percorso", "top", "continua così"]
    assert not comment_is_acceptable("Dal 2021 la tua costanza è evidente nella rincorsa.", banned=vietate)[0]
    assert not comment_is_acceptable("Il muscolo più grande è messo alla prova, resistenza al top.", banned=vietate)[0]
    assert comment_is_acceptable("La stoppa si chiude in fretta nelle prime serie.", banned=vietate)[0]
    assert banned_words(None) == [] and banned_words("senza elenco") == []


def test_tiene_i_commenti_buoni():
    for c in [
        "Lo yogurt greco rende la torta leggera.",
        "Le pause insegnano più di qualsiasi serie.",
        "Condividere il palco con il proprio figlio è un’emozione unica.",
        "No, i giorni no sono parte del vero lavoro.",
    ]:
        assert comment_is_acceptable(c)[0], c


def test_niente_variazioni_che_chiedono_auguri_o_battute():
    # da "chiudi con un augurio" uscivano code come "Buon riposo dopo
    # l'allenamento"; da "una battuta bonaria" "Se la tua ignoranza aprisse
    # una hamburgheria..."
    from GramAddict.core.ai_comment import _VARIATIONS
    assert not any("chiudi con un augurio" in v or "battuta" in v for v in _VARIATIONS)


def _args(**kw):
    from types import SimpleNamespace
    base = dict(ai_comments_enabled=True, ai_comments_space_url="http://x",
                ai_comments_prompt_hint="Vietati: costanza. Fine.", ai_comments_author_name="Roberto",
                ai_comments_language="Italian")
    base.update(kw)
    return SimpleNamespace(**base)


def test_se_il_primo_commento_viene_scartato_ne_chiede_un_altro(monkeypatch):
    from GramAddict.core import ai_comment
    risposte = iter(["Capisco la tua costanza in sala.", "Lo yogurt greco rende la torta leggera."])
    chiamate = []
    monkeypatch.setattr(ai_comment, "_call_space", lambda *a: chiamate.append(a) or next(risposte))
    assert ai_comment.generate_comment(_args(), "Torta fit allo yogurt greco e cacao", "x", "photo") == (
        "Lo yogurt greco rende la torta leggera."
    )
    assert len(chiamate) == 2


def test_non_insiste_oltre_il_secondo_tentativo_ne_dopo_uno_skip(monkeypatch):
    from GramAddict.core import ai_comment
    chiamate = []
    monkeypatch.setattr(ai_comment, "_call_space", lambda *a: chiamate.append(a) or "Capisco tutto.")
    assert ai_comment.generate_comment(_args(), "Torta fit allo yogurt greco e cacao", "x", "photo") is None
    assert len(chiamate) == 2 and ai_comment.last_rejection_reason()
    chiamate.clear()
    monkeypatch.setattr(ai_comment, "_call_space", lambda *a: chiamate.append(a) or None)
    assert ai_comment.generate_comment(_args(), "Torta fit allo yogurt greco e cacao", "x", "photo") is None
    assert len(chiamate) == 1


# --- lingua con ai-comments-language: auto ------------------------------------
def test_auto_sceglie_la_lingua_dalla_bio_non_dalla_caption():
    # 16-20/12 Roberto rispondeva in inglese a creator italiani con la caption
    # in inglese: "Everyone understood the assignment" (ver.sago), "Whenever
    # you want" (luca.tarantino03). Le bio vengono dallo storico del bot.
    from GramAddict.core.ai_comment import resolve_language
    italiani = [
        "Natural Athlete IFBB PRO 🇮🇹 & architect\n@esncom @teveo",
        "📩 lucatarantino2021@gmail.com\n@luke.fx9",
        "10 YEARS EXPERIENCE\n@gornation ATHLETE 🟰 SCAR10 for -10%\nItalian Champion 2025🏆",
        "Sport, food, emozioni e viaggi (non solo mentali)\nAllenati con me @bloomwell.world",
        "",
        None,
    ]
    for bio in italiani:
        assert resolve_language("auto", bio) == "Italian", bio
    stranieri = [
        "Science-Based Bodybuilding\n▫️ Owner @macrofactorapp \n▫️ I Trained Arms Every Day ⤵️",
        "The Original Lymphatic Drainage Pilates\n200,000+ women transformed",
    ]
    for bio in stranieri:
        assert resolve_language("auto", bio) == "English", bio
    # una lingua fissa nel config resta quella
    assert resolve_language("Italian", stranieri[0]) == "Italian"


def test_auto_bio_inglese_ma_caption_italiana_resta_italiano():
    # cottoaldente, 20/12: bio in inglese, caption "Oggi mi sono laureato in
    # nutrizione..." e il commento usciva in inglese.
    from GramAddict.core.ai_comment import resolve_language
    bio = "Science-Based Bodybuilding\n▫️ Owner @macrofactorapp \n▫️ I Trained Arms Every Day ⤵️"
    caption = 'Oggi mi sono laureato in nutrizione. Ogni giorno mi scrivete: "è sano?", "quanto ne mangio?"'
    assert resolve_language("auto", bio, caption) == "Italian"
    assert resolve_language("auto", bio, "Testing your fitness knowledge, how many did you get right?") == "English"


def test_allo_space_va_la_lingua_decisa_dalla_bio(monkeypatch):
    from GramAddict.core import ai_comment
    inviati = []
    monkeypatch.setattr(ai_comment, "_call_space", lambda u, k, p: inviati.append(dict(p)) or "Il sodio in peak week va gestito con calma.")
    ai_comment.generate_comment(
        _args(ai_comments_language="auto"), "Everyone understood the assignment today", "ver.sago", "reel",
        bio="Natural Athlete IFBB PRO 🇮🇹 & architect",
    )
    assert inviati[0]["language"] == "Italian"


def test_salta_le_caption_quiz_che_si_risolvono_solo_guardando_il_video():
    # 17/12 "Quale muscolo? Dimmelo nei commenti" -> "Indica il bicipite come
    # risposta al tuo quiz"; in prova il 20/12 lo stesso post ha avuto "Il
    # muscolo che cerchi e' il tricipite".
    for c in [
        "Quale muscolo? Dimmelo nei commenti 💪🏻",
        "Indovina quanti chili ho chiuso oggi",
        "Scrivi nei commenti quale esercizio preferisci",
        # jeffnippard 20/12 -> "Eight correct answers out of ten shows solid grasp."
        "Testing your fitness knowledge. How many did you get right out of 10?",
        "Can you guess which one is the real squat?",
    ]:
        assert caption_skip_reason(c) == "quiz da risolvere guardando il video", c
    assert caption_skip_reason("Ti alleni ma le gambe restano gonfie e pesanti?") is None



def test_al_modello_non_arriva_il_blocco_di_hashtag_in_coda(monkeypatch):
    # danielabenve, 21/12: post "Sarai sempre casa" su Messina, commento "Una
    # granita fresca e' il perfetto rimando al mare" preso dagli hashtag.
    # calisteriklugli, 21/12: togliendo anche gli hashtag in testa restava
    # "Segui per altre ricette" e il commento parlava di ricette sotto delle
    # flessioni. Si toglie solo il blocco in coda.
    from GramAddict.core import ai_comment
    inviati = []
    monkeypatch.setattr(ai_comment, "_call_space", lambda u, k, p: inviati.append(p["caption"]) or "Il sodio in peak week va gestito con calma.")
    casi = {
        "Sarai sempre casa. 🏠♥️ • • • • • #messina #sicilia #granita #briochecoltuppo": "Sarai sempre casa. 🏠♥️",
        "Oggi gambe pesanti, si parte.\n#gym": "Oggi gambe pesanti, si parte.",
        "#archer #pushup #johnny Segui per altre ricette #fitness #calisthenics": "#archer #pushup #johnny Segui per altre ricette",
        "Il mio #workout di oggi è durissimo": "Il mio #workout di oggi è durissimo",
        "Siamo il team #1": "Siamo il team #1",
        # senza abbastanza parole proprie gli hashtag sono l'unico contesto
        "Bellissimo #tramonto #arezzo #domeniche": "Bellissimo #tramonto #arezzo #domeniche",
        "#Ottobrata #arezzo #domeniche #Italia": "#Ottobrata #arezzo #domeniche #Italia",
    }
    for caption, atteso in casi.items():
        inviati.clear()
        ai_comment.generate_comment(_args(), caption, "tizio", "photo")
        assert inviati[0] == atteso


def test_scarta_i_commenti_con_i_puntini():
    # lisa_bazzaro, 21/12: caption di 1352 caratteri tagliata dallo Space a 800,
    # il modello ha copiato il pezzo mozzato.
    from GramAddict.core.ai_comment import comment_is_acceptable
    for c in ["Passare da 20 kg×6 a 20 kg×… mostra la crescita.", "Tre ingredienti e una base croccante..."]:
        ok, why = comment_is_acceptable(c)
        assert not ok and why == "contiene dei puntini (testo mozzato)", (c, why)
