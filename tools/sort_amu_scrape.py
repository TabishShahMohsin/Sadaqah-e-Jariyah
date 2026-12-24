"""Sort the AMU website scrape (_Inbox/AMU-Materials) with the normal sorter, one teacher at a time.

    python3 tools/sort_amu_scrape.py plan Architecture            prepare + decide every teacher of a department
    python3 tools/sort_amu_scrape.py plan Architecture --teacher "Mr. Sanjeev Maheshwari"
    python3 tools/sort_amu_scrape.py status Architecture          what each teacher's plan decided
    python3 tools/sort_amu_scrape.py apply Architecture           apply every decided plan (originals stay where they are)

What the scrape's structure adds: Faculty/<Department>/<Teacher>/ gives the credit (the teacher) and the department, and
Faculty/MANIFEST-faculty.json the source address of each file; both go to the sorter as notes. Files that look like
students' marks, attendance or result lists are held back before the sorter sees them (listed in held.json), and
files the site lists twice (sameAs in the manifest) are never sent twice.
Plans are named amu-<department>-<teacher> in .sej-cache/sort/, so the admin page and sort_inbox.py can see them too.
"""
import argparse, json, os, re, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
SCRAPE = os.path.join(REPO, "_Inbox", "AMU-Materials", "Faculty")
SORT = os.path.join(REPO, ".sej-cache", "sort")
PY = sys.executable

# names that say a file is about students, not study material
PERSONAL_NAME = re.compile(r"(?i)sessional[\s_-]*marks|marks.{0,20}sessional|attendance|award\s*list|marks?\s*(list|sheet|statement)|"
                           r"(?<![a-z])results?(?![a-z])(?![\s_-]*(of|and)[\s_-]+(analysis|discussion))|roll\s*(no|list)|"
                           r"enrol+ment|faculty\s*no|merit\s*list|selected\s*candidates|internal\s*marks|grade\s*sheet")
# a page with many AMU faculty/enrolment numbers is a list of students
ID_RE = re.compile(r"\b\d{2}[A-Z]{3,6}\d{3}\b|\b[A-Z]{2}\d{4}\b|\bG[A-Z]\d{4}\b")


def save_plan(plan, path):
    """write plan.json whole or not at all (a run cut short must not leave half a file)"""
    with open(path + ".tmp", "w") as fh:
        json.dump(plan, fh, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def personal(path):
    """Why this file looks like a list of students (or '' if it doesn't)."""
    name = os.path.basename(path)
    if PERSONAL_NAME.search(name):
        return f"name: {PERSONAL_NAME.search(name).group(0)}"
    if path.lower().endswith(".pdf"):
        try:
            import logging
            from pypdf import PdfReader
            logging.disable(logging.WARNING)       # pypdf's font warnings
            r = PdfReader(path, strict=False)
            text = " ".join((r.pages[i].extract_text() or "") for i in range(min(2, len(r.pages))))
            ids = set(ID_RE.findall(text))
            if len(ids) >= 8:
                return f"{len(ids)} enrolment/faculty numbers on its first pages"
            if re.search(r"(?i)\b(sessional|attendance)\b.{0,80}\b(marks|percentage|%)", text) and len(ids) >= 3:
                return "sessional marks or attendance with student numbers"
        except Exception:  # noqa: BLE001
            pass
    return ""


def manifest():
    m = json.load(open(os.path.join(SCRAPE, "MANIFEST-faculty.json")))
    return {os.path.join(os.path.dirname(SCRAPE), f["path"]): f for f in m["files"] if f.get("url")}


USEFUL = "Department (Useful Downloads)"


def teachers(dept, only=None):
    """each teacher's folder, and the department's Useful Downloads page as one more"""
    d = os.path.join(SCRAPE, dept)
    out = [(t, os.path.join(d, t)) for t in sorted(os.listdir(d))
           if os.path.isdir(os.path.join(d, t)) and (not only or t == only)] if os.path.isdir(d) else []
    u = os.path.join(os.path.dirname(SCRAPE), "Departments", dept, "Useful Downloads")
    if os.path.isdir(u) and (not only or only == USEFUL):
        out.append((USEFUL, u))
    for poly in ("University Polytechnic (Boys)", "University Women's Polytechnic"):
        for page, label in (("Useful Downloads", USEFUL), ("Laboratories", "Section Laboratories")):
            u = os.path.join(os.path.dirname(SCRAPE), "Polytechnics", poly, dept, page)
            if os.path.isdir(u) and (not only or only == label):
                out.append((label, u))
    if not out:
        sys.exit(f"no department folder {d}")
    return out


def run(*cmd):
    return subprocess.run([PY, *cmd], cwd=REPO, text=True, capture_output=True)


# a department's name as the programmes call it (Bio-chemistry (Life Sciences) -> Biochemistry …)
DEPT_SUBJECT = {"Statistics and Operations Research": "Statistics|Operations Research|Data Science",
                "Bio-chemistry (Life Sciences)": "Biochemistry", "Applied Physics": "Materials Science",
                "Petroleum Studies": "Petroleum", "Computer Science": "Computer",
                "Industrial Chemistry": "Industrial Chemistry", "Chemistry": "Chemistry",
                "Interdisciplinary Biotechnology Unit": "Biotechnology",
                "Interdisciplinary Department of Remote Sensing and GIS Applications": "Remote Sensing",
                "Wildlife Sciences": "Wildlife|Biodiversity"}


# departments whose programmes are named for them in catalog/programmes.json (else matched by subject name)
DEPT_PROGS = {"Physics": ["bsc-physics", "msc-physics"], "Chemistry": ["bsc-chem", "msc-chem"],
              "Industrial Chemistry": ["bsc-indchem", "msc-indchem"], "Computer Science": ["bsc-csa", "mca"],
              "Statistics and Operations Research": ["bsc-stats", "msc-stats", "msc-or", "msc-ds"],
              "Bio-chemistry (Life Sciences)": ["bsc-biochem", "msc-biochem"], "Museology": ["msc-museology"],
              "Wildlife Sciences": ["msc-wildlife", "msc-biodiversity"], "Interdisciplinary Biotechnology Unit": ["msc-biotech"],
              "Interdisciplinary Department of Remote Sensing and GIS Applications": ["msc-rs"],
              "Mathematics": ["bsc-maths", "msc-maths"], "Geology": ["bsc-geology", "msc-geology", "msc-hydrogeology"],
              "Geography": ["bsc-geography", "msc-geography"], "Zoology": ["bsc-zoology", "msc-zoology"],
              "Botany": ["bsc-botany", "msc-botany"],
              "Commerce": ["bcom", "bba", "mcom", "mba-fin", "mba-hr", "mba-irm", "mba-ttm"],
              "Business Administration": ["mba", "mba-ib", "mba-ibf", "mba-ha"],
              # Faculty of Social Sciences
              "Economics": ["ba-economics", "ma-economics"], "History": ["ba-history", "ma-history"],
              "Education": ["ba-education", "bed", "itep", "ma-education", "med"],
              "Islamic Studies": ["ba-islamic", "ma-islamic"], "Library and Information Science": ["blisc", "mlisc"],
              "Mass Communication": ["ma-masscomm"], "Physical Education": ["bped", "mped"],
              "Political Science": ["ba-polsci", "ma-polsci", "ma-pubadmin", "ma-humanrights"],
              "Psychology": ["ba-psychology", "ma-psychology"], "Social Work": ["ba-socialwork", "msw"],
              "Sociology": ["ba-sociology", "ma-sociology"], "Advanced Centre for Women's Studies": ["ba-womens", "ma-womens"],
              "Law": ["ballb", "llm"], "Law - Murshidabad": ["ballb"], "Law - Malappuram": ["ballb"],
              # Faculty of Engineering & Technology
              "Computer Engineering": ["btech-coe", "btech-ai", "mtech-cse", "mtech-ai"],
              "Electronics Engineering": ["btech-ece", "btech-vlsi", "mtech-ecsd", "mtech-vlsi", "mtech-wn", "mtech-csp"],
              "Electrical Engineering": ["btech-ee", "be-ee", "mtech-ee"],
              "Mechanical Engineering": ["btech-me", "btech-auto", "be-me", "mtech-md", "mtech-robo", "mtech-thermal", "mtech-ipe"],
              "Civil Engineering": ["btech-ce", "be-ce", "mtech-struct", "mtech-env", "mtech-hyd", "mtech-sustain",
                                    "mtech-quake", "mtech-geotech"],
              "Chemical Engineering": ["btech-che", "mtech-chem"], "Petroleum Studies": ["btech-pk", "mtech-petro"],
              "Applied Physics": ["mtech-mst"], "Applied Chemistry": ["msc-polymer"], "Applied Mathematics": [],
              # University Polytechnic (Boys) and Women's Polytechnic: sections teach the diploma programmes
              "Civil Engineering Section": ["dip-ce", "adft"], "Mechanical Engineering Section": ["dip-me"],
              "Electrical Engineering Section": ["dip-ee", "dip-ei", "dip-ec", "dip-cs"],
              "Leather and Footwear Technology": ["dip-lft"], "Architecture Section": ["dip-arch", "dip-id"],
              "Applied Sciences and Humanities Section": ["dip-ce", "dip-me", "dip-ee", "dip-ei", "dip-ec", "dip-cs", "dip-lft"],
              "Computer Engg. Section - Women's Polytechnic": ["wdip-co", "wdip-it"],
              "Electronics Engg Section Women\u2019s Polytechnic": ["wdip-el", "wdip-cm"],
              "Applied Science and Humanities Section Women's Polytechnic": ["wdip-co", "wdip-it", "wdip-el", "wdip-cm", "wdip-sp", "wdip-cdgt", "wdip-id"],
              "Costume Design and Dress Making Section": ["wdip-cdgt", "wdip-id"],
              "Secretarial Practice Section Women's Polytechnic": ["wdip-sp"]}
DEPT_PROGS.update({
    # Faculties of Arts, International Studies, Theology, Agricultural Sciences
    "English": ["ba-english", "ba-commenglish", "ma-english", "ma-elt"], "Hindi": ["ba-hindi", "ma-hindi"], "Urdu": ["ba-urdu", "ma-urdu"],
    "Sanskrit": ["ba-sanskrit", "ma-sanskrit"], "Arabic": ["ba-arabic", "ma-arabic"], "Persian": ["ba-persian", "ma-persian"],
    "Philosophy": ["ba-philosophy", "ma-philosophy"], "Linguistics": ["ba-linguistics", "ma-linguistics"],
    "Modern Indian Languages": ["ba-mil", "ma-malayalam", "ma-bengali"], "Fine Arts": ["bva", "mva"],
    "Foreign Languages": ["ba-french", "ba-german", "ba-russian", "ba-spanish", "ba-chinese", "ma-french", "ma-german", "ma-russian", "ma-spanish", "ma-chinese"],
    "West Asian Studies and North African Studies": ["ba-intl", "ma-westasian"], "Strategic & Security Studies": ["ma-intlpol"],
    "Sunni Theology": ["ba-sunni", "ma-sunni"], "Shia Theology": ["ba-shia", "ma-shia"],
    "K. A. Nizami Centre for Quranic Studies": ["ba-quranic", "ma-quranic"], "Home Sciences": ["msc-foodnutrition", "msc-resource"],
    "Agricultural Microbiology": ["msc-agmicro"], "Post Harvest Engineering and Technology": ["mtech-pfe", "btech-ft"],
    "Agricultural Eco. & Business Mngt": ["mba-agri"], "Agricultural Eco.  & Business Mngt.": ["mba-agri"],
    # AMU's centres at Murshidabad and Malappuram teach the same programmes
    "Education - Murshidabad": ["bed", "med", "ba-education", "ma-education", "itep"], "Education - Malappuram": ["bed", "med", "ba-education", "ma-education", "itep"],
    "Business Administration - Murshidabad": ["mba", "bba"], "Business Administration - Malappuram": ["mba", "bba"]})
UNANI = {"Amraze Jild wa Zohrawiya", "Ilaj-Bit-Tadbeer", "Ilmul Advia", "Ilmul Amraz", "Ilmul Atfal", "Jarahat", "Kulliyat", "Moalajat (Medicine)",
         "Niswan wa Qabalat", "Saidla", "Tahaffuzi-wa-Samaji-Tib", "Tashreeh wa Munafeul Aza", "Tashreehul Badan"}
for _d in UNANI:
    DEPT_PROGS[_d] = ["bums"]
UNANI_NOTE = ("This is a department of Ajmal Khan Tibbiya College (Faculty of Unani Medicine). The site has the BUMS programme "
              "(Faculty-of-Unani-Medicine/BUMS/Prof-1 ... Prof-4), one course per subject: put a file in the course of its subject "
              "(the topic decides, also when the label names an older paper), in Complete-Notes unless a unit is clear. Material "
              "that is only for M.D./M.S. (Unani) students goes to the same subject's BUMS course when it teaches that subject. ")
ARTS = {"English", "Hindi", "Urdu", "Sanskrit", "Arabic", "Persian", "Philosophy", "Linguistics", "Modern Indian Languages", "Fine Arts",
        "Foreign Languages", "West Asian Studies and North African Studies", "Strategic & Security Studies", "Sunni Theology", "Shia Theology",
        "K. A. Nizami Centre for Quranic Studies"}
MEDICAL = {"Anatomy", "Physiology", "Bio-chemistry (JNMC)", "Pharmacology", "Pathology", "Microbiology", "Forensic Medicine",
           "Medicine", "Surgery", "Orthopaedic Surgery", "Obstetrics and Gynaecology", "Paediatrics", "Psychiatry",
           "Anaesthesiology", "Radio-Diagnosis", "Radiotherapy", "Cardiology", "TB and Chest Diseases", "Dermatology",
           "Cardiothoracic Surgery", "Plastic Surgery", "Paediatric Surgery", "Community Medicine", "Ophthalmology",
           "OTO-Rhino-Laryngology (E.N.T.)"}
for _d in MEDICAL:
    DEPT_PROGS[_d] = ["mbbs", "bds"]
DENTAL = {"Prosthodontics-Dental Material", "Public Health Dentistry", "Orthodontics and Dentofacial Orthopedics and Dental Anatomy",
          "Periodontology", "Oral & Maxillofacial Surgery", "Oral Pathology and Microbiology", "Conservative Dentistry & Endodontics",
          "Paediatrics & Preventive Dentistry", "Oral Medicine and Radiology"}
for _d in DENTAL:
    DEPT_PROGS[_d] = ["bds"]
DENT_NOTE = ("This is a department of Dr. Ziauddin Ahmad Dental College (Faculty of Medicine). The site has the BDS programme "
             "(Faculty-of-Medicine/BDS/Prof-1 … Prof-4: I, II, III and Final BDS), with courses named by their AMU paper codes (e.g. BDS421-BDS422 for Orthodontics Part A+B); "
             "each course lists named units (topics): put a file in the unit of its topic. Dental Anatomy "
             "material goes to BDS109-BDS110, Dental Materials to BDS211-BDS212, pre-clinical lab work to BDS2P5 / BDS2P6. Material for MDS "
             "(postgraduate) students, and the Diploma in Dental Mechanics, are not on the site: decide review for those. ")
MED_NOTE = ("This is a department of Jawaharlal Nehru Medical College (Faculty of Medicine). The site has the MBBS programme "
            "(Faculty-of-Medicine/MBBS/Prof-1 … Prof-4). Under the CBME scheme psychiatry, dermatology, respiratory medicine and "
            "radiodiagnosis material for MBBS students goes to General Medicine, and anaesthesiology to General Surgery "
            "(orthopaedics has its own course). Material for MBBS students goes to the MBBS course of its subject, in the unit "
            "or Complete-Notes (Community Medicine is MBBD3104-MBBD3105, Ophthalmology MBBD3102, ENT MBBD3103). Nothing for "
            "MD/MS, B.Sc. Paramedical or nursing students is on the site: decide review for those (do not invent a course). Material "
            "for BDS students goes to the BDS programme's course of that subject (Faculty-of-Medicine/BDS/Prof-N/<codes>_...). ")
POLYTECHNIC = {d for d in DEPT_PROGS if "Section" in d or d == "Leather and Footwear Technology"}
POLY_NOTE = ("This is a section of AMU's University Polytechnic (or Women's Polytechnic): it teaches the three-year Diploma in "
             "Engineering, whose courses are under Faculty-of-Engineering-and-Technology/Diploma/<Branch>/Sem<n>/ (shared science and "
             "humanities courses in Diploma/Shared-Courses or Diploma/Womens-Shared-Courses). Current course codes start with P "
             "(University Polytechnic, e.g. PME601C) or W (Women's Polytechnic, e.g. WEL603C); the first digit is the semester. Older "
             "diploma codes (BME-605, BCE-403, BLC-501, WLE-205, WIT-102 ...) are the previous scheme: place such material in today's "
             "diploma course that teaches the same topic. Many of these teachers also teach B.E. (Evening) or B.Tech courses (codes "
             "like MEH3450, MEC6270, ELA2110): those files go to the B.Tech/B.E. course, not the diploma. Architecture "
             "Assistantship and Interior Design have only their 5th-semester courses on the site: other architecture material is review. ")
ENGINEERING = {"Computer Engineering", "Electronics Engineering", "Electrical Engineering", "Mechanical Engineering",
               "Civil Engineering", "Chemical Engineering", "Petroleum Studies", "Applied Physics", "Applied Chemistry",
               "Applied Mathematics"}
SERVICE = {"Applied Physics", "Applied Chemistry", "Applied Mathematics"}
ENG_OLD = ("Only today's schemes are on the site. The B.Tech is four years: semesters 1-2 are the common first-year courses "
           "(Faculty-of-Engineering-and-Technology/BTech-and-BE/First-Year-Common, the Phys-Sem and Chem-Sem halves), shared by "
           "every branch; courses taught to several branches sit in BTech-and-BE/Shared-Courses; B.E. (Evening) courses (codes "
           "starting with E, like EAMS2110) sit with the day course of the same number. Older course codes (CO-309, EL-340, "
           "ME-213, AM-112, AMS2620 for AMS2622 …) are listed as older codes of today's courses: find_courses finds them. "
           "Old-scheme material goes to today's course that teaches the same topic (match the topic and unit, not the old "
           "semester number); say which old course it was in the reason. ")
SERVICE_NOTE = ("This is a service department: it teaches its courses (codes like AMS/APS/ACS, older AM/AP/AC) to every "
                "engineering branch, so those courses sit inside each branch's folder, in First-Year-Common or in Shared-Courses. "
                "Place a file in the course its code or label names, in the branch it names; when the same paper is taught to "
                "several branches under one code, use that code's course. ")

SOCIAL_SCIENCES = {"Economics", "History", "Education", "Islamic Studies", "Library and Information Science",
                   "Mass Communication", "Physical Education", "Political Science", "Psychology", "Social Work",
                   "Sociology", "Advanced Centre for Women's Studies"}
LAW_OLD = ("The B.A. LL.B. (Hons.) course codes (BLB101 ... BLBX13, with LLB501 ... LLB808 for semesters V-VIII) are those of "
           "the Controller's CBCS list; a file labelled with such a code (BLB-101, LLB 601) goes to that course. Older B.A. LL.B. "
           "material goes to today's course that teaches the topic. LL.M. material (I-IV semester, or a specialisation group: "
           "Constitutional, Criminal, Family, Labour, Commercial Law) goes to the LL.M. course. The Centres at Murshidabad and "
           "Malappuram teach the same B.A. LL.B.: their material goes to the same courses.")
SS_OLD = ("Most files predate today's schemes. Old three-year B.A. (CBCS, semesters I-VI, codes like ECB-101 or SWB-151) "
          "material goes to today's four-year B.A. (Hons.) course that teaches the same topic. Old two-year M.A. material "
          "goes to today's M.A. course that teaches the topic, else the 4th-year (Sem7 or Sem8) B.A. (Hons.) course that "
          "does, else the B.A. course that does (say in the reason which old course it was). B.Ed., M.Ed., B.P.Ed., "
          "M.P.Ed., B.Lib.I.Sc., M.Lib.I.Sc. and MSW material goes to that programme's course.")

# programmes a department renamed: old material goes to the new one
DEPT_RENAMED = {"Commerce": "The department's older master's programmes became MBAs: MFC (Master of Finance & Control) is "
                            "MBA (Finance), MHRM is MBA (Human Resource), MIRM is MBA (Insurance & Risk) and MTTM is MBA "
                            "(Tourism & Travel), and MTA (Master of Tourism Administration) is MBA (Tourism & Travel) too; their material "
                            "goes to the matching MBA course. PGDBF (PG Diploma in Business Finance) material goes to the MBA "
                            "(Finance) course that teaches the topic; BRIM (the old bachelor's in risk and insurance) material "
                            "to the B.Com. course that does. Old two-year M.Com. "
                            "material goes to the one-year M.Com. course that teaches the topic, else the 4th-year "
                            "(Sem7 or Sem8) B.Com. (Hons.) course that does, else the B.Com. course that does."}


def is_own(p, dept):
    """does programme p belong to this department?"""
    if dept in DEPT_PROGS:
        return p["id"] in DEPT_PROGS[dept]
    name = (p["name"] + " " + p["branch"].replace("-", " ")).lower()
    subs = [x.lower() for x in DEPT_SUBJECT.get(dept, dept).split("|")]
    if dept == "Chemistry":                         # not Industrial Chemistry, Biochemistry or Polymer chemistry
        return "chemistry" in name and not re.search(r"industrial|bio|polymer", name)
    return any(x in name for x in subs)


def dept_context(dept):
    """What the sorter should know about this department: its programmes on the site and how its old material maps."""
    pg = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    progs = [p for p in pg["programmes"] if p.get("published") and is_own(p, dept)]
    lines = "; ".join(f"{p['degree'].rstrip(' ·')} {p['name']} (programme id {p['id']}, folder {p['branch']}, "
                      f"{len(p['semesters'])} semesters)" for p in progs)
    pgs = [p for p in progs if p["degree"].startswith("M")]
    old_pg = ("Only today's schemes are on the site; old-scheme material passes to today's course that teaches the same "
              "subject, as departments do when a scheme changes. For old M.A./M.Sc. material: the M.Sc. course that "
              "teaches the topic, else the 4th-year (Sem7 or Sem8) B.Sc. (Hons.) course that does, else the B.Sc. (Hons.) "
              "course that does (say in the reason that it was old M.A./M.Sc. material). ") if pgs else ""
    if dept in DEPT_RENAMED:
        old_pg = "Only today's schemes are on the site. " + DEPT_RENAMED[dept] + " "
    if dept in SOCIAL_SCIENCES or dept in ARTS or dept.startswith(("Education -", "Business Administration -")):
        old_pg = "Only today's schemes are on the site. " + SS_OLD + " "
    if dept.startswith("Law"):
        old_pg = "Only today's schemes are on the site. " + LAW_OLD + " "
    if dept in DENTAL:
        return ("THIS DEPARTMENT'S PROGRAMMES ON THE SITE: " + (lines or "none") + ". " + DENT_NOTE +
                "Published papers, case reports, theses and the teacher's own research are rejected; marks, attendance, "
                "rosters, duty lists, timetables and lists of students are rejected.")
    if dept in UNANI:
        return ("THIS DEPARTMENT'S PROGRAMMES ON THE SITE: " + (lines or "none") + ". " + UNANI_NOTE +
                "Published papers, case reports, theses and the teacher's own research are rejected; marks, attendance, "
                "rosters, duty lists, timetables and lists of students are rejected.")
    if dept == "Women's College":
        return ("Women's College teaches undergraduates of every faculty (B.A., B.Sc., B.Com.): the teacher's subject shows in "
                "the files. Place each file in today's undergraduate course of that subject that teaches the topic (B.A. (Hons.), "
                "B.Sc. (Hons.) or B.Com. (Hons.) of any department), whatever old semester or course code the label carries (old "
                "schemes were three years, CBCS); say the old course in the reason. Whole published books and book scans, notices, "
                "timetables, marks and lists of students are rejected. If no current course covers the topic, decide review.")
    if dept in MEDICAL:
        return ("THIS DEPARTMENT'S PROGRAMMES ON THE SITE: " + (lines or "none") + ". " + MED_NOTE +
                "Published papers, case reports, theses and the teacher's own research are rejected; marks, attendance, "
                "rosters, duty lists, timetables and lists of students are rejected.")
    if dept in POLYTECHNIC:
        return ("THIS SECTION'S PROGRAMMES ON THE SITE: " + (lines or "none") + ". " + POLY_NOTE +
                "If no current course covers the topic, decide review. Published papers, theses and the teacher's own research are "
                "rejected; marks, attendance, seating plans, timetables and lists of students are rejected.")
    if dept in ENGINEERING:
        old_pg = ENG_OLD + (SERVICE_NOTE if dept in SERVICE else "")
        return ("THIS DEPARTMENT'S PROGRAMMES ON THE SITE: " + (lines or "none of its own (see below)") + ". " + old_pg +
                "Rules for this collection: a file whose name or header says M.Tech/MTech/M.Sc./Ph.D goes to a postgraduate "
                "programme's course (never an undergraduate one); B.Tech/B.E./UG goes to an undergraduate course. If no current "
                "course covers the topic, or the level (UG/PG) is unclear, decide review. Published papers, book chapters, "
                "theses, conference or project proposals and the teacher's own research are rejected; marks, attendance, "
                "seating plans and lists of students are rejected.")
    return ("THIS DEPARTMENT'S PROGRAMMES ON THE SITE: " + (lines or "none yet") + ". " + old_pg +
            "Rules for this collection: a file whose name or header says M.Sc./MSc/M.A./M.Com/MBA/M.Phil goes to the postgraduate "
            "programme above (never an undergraduate course); B.Sc./BSc/B.A./B.Com/BBA/UG goes to the undergraduate one (never a "
            "postgraduate course). Most files predate today's schemes: old B.Sc. was three years (semesters I-VI, CBCS) and "
            "old M.Sc. four semesters; place such a file in today's course that teaches the same topic (match the topic and "
            "unit, not the old semester number) and say which old course it was in the reason. If no current course covers "
            "the topic, or the level (UG/PG) is unclear, decide review. Published papers, book chapters, theses and the "
            "teacher's own research are rejected; marks, attendance and lists of students are rejected.")


def cmd_plan(a):
    man = manifest()
    for teacher, folder in teachers(a.dept, a.teacher):
        name = f"amu-{slug(a.dept)}-{slug(teacher)}" + (f"-p{a.part.split('/')[0]}" if a.part else "")
        files, held = [], []
        if a.resort:                                 # only what an earlier round held back for want of a programme
            name = f"amu-{slug(a.dept)}-{slug(teacher)}-resort"
            if os.path.exists(os.path.join(SORT, name, "plan.json")) or os.path.exists(os.path.join(SORT, name, "nothing")):
                continue
            for n in plans(a.dept):
                base = f"amu-{slug(a.dept)}-{slug(teacher)}"
                if not (n == base or re.fullmatch(re.escape(base) + r"-p\d+", n)):
                    continue
                for it in json.load(open(os.path.join(SORT, n, "plan.json")))["items"]:
                    o = it.get("outcome") or {}
                    why = o.get("reason") or ""
                    if it.get("parent") or not it.get("orig_path"):
                        continue
                    if o.get("action") == "review" or (o.get("action") == "reject" and re.search(
                            r"(?i)not (a|an|yet|in)\b.{0,30}(programme|program|archive|curricul)|no \w+ programme|"
                            r"programme (is )?not|not on the site", why)):
                        f = os.path.join(REPO, it["orig_path"].replace("@REPO/", ""))
                        if os.path.exists(f):
                            files.append(f)
            files = sorted(set(files))
        for dp, _, fns in ([] if a.resort else os.walk(folder)):
            for f in sorted(fns):
                if f.startswith("."):
                    continue
                p = os.path.join(dp, f)
                why = personal(p)
                (held.append({"file": os.path.relpath(p, REPO), "why": why}) if why else files.append(p))
        if a.part:                                   # a big folder is prepared in parts (each part is its own plan)
            k, n = map(int, a.part.split("/"))
            files = sorted(files)[(k - 1) * len(files) // n:k * len(files) // n]
            held = held if k == 1 else []
        os.makedirs(os.path.join(SORT, name), exist_ok=True)
        json.dump(held, open(os.path.join(SORT, name, "held.json"), "w"), ensure_ascii=False, indent=1)
        if not files:
            open(os.path.join(SORT, name, "nothing"), "w").close()
            print(f"{name}: nothing to sort ({len(held)} held back)")
            continue
        urls = [man[p]["url"] for p in files if p in man][:3]
        who = f"Department of {a.dept}, AMU" if teacher == USEFUL else teacher
        note = ((f"Files the Department of {a.dept} posts under 'Useful Downloads' on amu.ac.in (lab manuals, syllabi, "
                 "notices and forms mixed together; only study material is kept)") if teacher == USEFUL else
                f"Study material that {teacher} (Department of {a.dept}, AMU) posted on their faculty profile on amu.ac.in")
        note += (f"{' (e.g. ' + ', '.join(urls) + ')' if urls else ''}. File names are the labels the site shows. "
                "Older course codes (AR103, CO309 …) are listed as older codes of today's courses: find_courses finds them. "
                "Only place what is study material for an AMU course; notices, forms and outside competitions are rejected. "
                "The file names are the teacher's own labels and can be trusted: when the pages cannot be read (handwritten or "
                "image-only scans), place by the label — the course it names, at the level it names, in the unit it names "
                "when today's course teaches that topic in that unit, else Complete-Notes (a label that names the course but no unit, "
                "like 'Numerical Analysis notes part 4', goes to Complete-Notes) — instead of sending it to review.")
        note += " " + dept_context(a.dept)
        if a.note:
            note += " " + a.note
        r = run("tools/sort_inbox.py", "prepare", *files, "--name", name, "--credit", who, "--note", note, "--budget", str(a.budget))
        print((r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout + r.stderr).strip() else name)
        if "PREPARED" in r.stdout or "prepared" in r.stdout:
            d = run("tools/sort_inbox.py", "decide", name)
            out = (d.stdout + d.stderr).strip().splitlines()
            print("  " + (out[-2] if len(out) > 1 else (out[-1] if out else "decided")))
            if os.path.isfile(os.path.join(SORT, name, "plan.json")):
                g = guard(name)
                if g:
                    print(f"  {g} placement(s) moved to review (postgraduate label, new course or low confidence)")
        if held:
            print(f"  held back {len(held)}: " + "; ".join(f"{os.path.basename(h['file'])} ({h['why']})" for h in held[:4]))


def handled():
    """Every scrape file (path and sha256) an earlier plan or hold already dealt with."""
    seen, shas = set(), set()
    for n in os.listdir(SORT):
        f = os.path.join(SORT, n, "plan.json")
        if n.startswith("amu-") and os.path.isfile(f):
            for it in json.load(open(f))["items"]:
                if it.get("orig_path"):
                    seen.add(it["orig_path"].replace("@REPO/", ""))
                if it.get("orig_sha"):
                    shas.add(it["orig_sha"])
        f = os.path.join(SORT, n, "held.json")
        if os.path.isfile(f):
            seen.update(h["file"] for h in json.load(open(f)))
    return seen, shas


def in_review():
    """Scrape files whose latest decision is 'review' and that no later plan placed: {repo path: why}."""
    from sorter import known
    import sej
    st = sej.load_state()
    filed = known.index(REPO, st)
    last = {}
    for n in sorted(os.listdir(SORT), key=lambda n: os.path.getmtime(os.path.join(SORT, n))):
        f = os.path.join(SORT, n, "plan.json")
        if n.startswith("amu-") and os.path.isfile(f):
            for it in json.load(open(f))["items"]:
                if it.get("orig_path") and it.get("orig_sha") and not it.get("parent"):
                    last[it["orig_path"].replace("@REPO/", "")] = (it["orig_sha"], it.get("outcome") or {})
    return {p: o.get("reason") or "" for p, (h, o) in last.items() if o.get("action") == "review" and h not in filed}


# a review that a second look can't change: whose work it is, not where it goes
FINAL_REVIEW = re.compile(r"(?i)IGNOU|egyankosh|publish|copyright|\u00a9|research (paper|article)|journal|\bMDS\b|textbook|notice|wikipedia|UNEP|\bbook\b")


def cmd_rest(a):
    """The files of a department no plan has seen yet, all its teachers in one plan (amu-<department>-rest): each file
    carries its own teacher's credit. Resumable: run it again until it says decided."""
    from sorter import stages
    name = f"amu-{slug(a.dept)}-{('again' + (a.round or '')) if a.review else 'rest'}"
    work = os.path.join(SORT, name)
    ip = os.path.join(work, "items.json")
    if os.path.isfile(os.path.join(work, "plan.json")) or os.path.exists(os.path.join(work, "nothing")):
        print(f"{name}: decided"); return
    if not os.path.exists(ip):
        import hashlib
        seen, shas = handled()
        files, held, who = [], [], {}
        if a.review:                                # what earlier rounds left for a person: the site has grown since
            for p, why in sorted(in_review().items()):
                q = p.split("/")                       # _Inbox/AMU-Materials/<Faculty|Departments|Polytechnics>/<department>/<teacher>/…
                if len(q) > 4 and q[3] == a.dept and not FINAL_REVIEW.search(why) and os.path.exists(os.path.join(REPO, p)):
                    files.append(os.path.join(REPO, p))
                    who[p] = q[4] if q[2] == "Faculty" and len(q) > 5 else f"Department of {a.dept}, AMU"
        for t in [] if a.review else sorted(os.listdir(os.path.join(SCRAPE, a.dept))):
            for dp, _, fns in os.walk(os.path.join(SCRAPE, a.dept, t)):
                for f in sorted(fns):
                    p = os.path.join(dp, f)
                    if f.startswith(".") or os.path.relpath(p, REPO) in seen:
                        continue
                    h = hashlib.sha256(open(p, "rb").read()).hexdigest()
                    if h in shas:
                        continue
                    shas.add(h)
                    why = personal(p)
                    if why:
                        held.append({"file": os.path.relpath(p, REPO), "why": why})
                    else:
                        files.append(p); who[os.path.relpath(p, REPO)] = t
        os.makedirs(work, exist_ok=True)
        json.dump(held, open(os.path.join(work, "held.json"), "w"), ensure_ascii=False, indent=1)
        if not files:
            open(os.path.join(work, "nothing"), "w").close()
            print(f"{name}: nothing left ({len(held)} held back)"); return
        note = (f"Study material that teachers of {'the' if a.dept.endswith('College') else 'the Department of'} {a.dept}, AMU, posted on their faculty profiles on amu.ac.in. "
                "File names are the labels the site shows; they are the teachers' own and can be trusted: when the pages cannot be "
                "read (handwritten, Urdu/Hindi/Arabic or image-only scans), place by the label and what you see in the page images, else "
                "Complete-Notes, instead of sending it to review. Older course codes are listed as older codes of today's courses: "
                "find_courses finds them. Only place what is study material for an AMU course; notices, forms and outside "
                "competitions are rejected. " + dept_context(a.dept))
        from sorter import ingest
        items = []
        for p in files:
            t = who[os.path.relpath(p, REPO)]
            it = ingest.new_item(items, f"{t}/{os.path.basename(p)}", p)
            (it or items[-1])["credit"] = t
        stages.save_json(ip, {"slug": name, "inputs": [os.path.join(SCRAPE, a.dept)], "credit": None, "note": note, "permission": None,
                              "submission": None, "items": items, "prepared": False}, REPO)
        print(f"{name}: {len(files)} files, {len(held)} held back")
    meta = json.load(open(ip))
    if not meta.get("prepared"):
        r = run("tools/sort_inbox.py", "prepare", "x", "--name", name, "--budget", str(a.budget))
        out = (r.stdout + r.stderr).strip().splitlines()
        print(out[-1] if out else name)
        return
    r = run("tools/sort_inbox.py", "decide", name, "--jobs", str(a.jobs))
    out = (r.stdout + r.stderr).strip().splitlines()
    if os.path.isfile(os.path.join(work, "plan.json")):
        print(f"{name}: decided; {guard(name, second=a.review)} held for review · {out[-2] if len(out) > 1 else ''}")
    else:
        print(out[-1] if out else name)


# a postgraduate label on a file (the site's own title) means a postgraduate course, never an undergraduate one
PG_LABEL = re.compile(r"(?i)\b(LL\.?\s?M|M\.?\s?Com|MBA|MHRM|MIRM|M\.?\s?Ed\b|M\.?\s?P\.?\s?Ed|MSW|M\.?\s?Lib|M\.?\s?Tech|M\.?\s?Arch|M\.?\s?Sc|M\.?\s?A\b|M\.?\s?Phil|Ph\.?\s?D|"
                      r"Master\s+of|PG\s+Diploma|M\.?\s?Planning)")
UG_PROGS = ("/BCom/", "/BBA/", "/BArch/", "/BTech-and-BE/", "/BCA/", "/BSc", "/BSc-", "/BA-", "/BEd/", "/BPEd/", "/ITEP/", "/BLibISc/", "/BA-LLB/", "/BVA/")
PG_PROGS = ("/MSc-", "/MTech/", "/MArch/", "/MPlan/", "/MCA/", "/MCom/", "/MBA/", "/MBA-", "/MA-", "/MEd/", "/MPEd/", "/MSW/", "/MLibISc/", "/LLM/", "/MVA/")
UG_LABEL = re.compile(r"(?i)\b(LL\.?\s?B|B\.?\s?Sc|B\.?\s?A\b|B\.?\s?Ed\b|B\.?\s?P\.?\s?Ed|B\.?\s?Lib|B\.?\s?Tech|B\.?\s?Com|BBA|BCA|B\.?\s?Arch|under\s?graduate)")


def own_folder(path, dept):
    """Is this path inside one of the department's own programme folders (by subject)?"""
    if dept in ENGINEERING or dept in POLYTECHNIC:    # engineering teachers also teach first-year, shared, B.E. and diploma courses
        return path.startswith("Faculty-of-Engineering-and-Technology/")
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    own = [p["branch"] + "/" for p in pgj["programmes"] if is_own(p, dept)]
    return not own or path.startswith(tuple(own))


def _syllabi():
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import sej as _sej
    from sorter import syllabi as _syl
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    st = _sej.load_state()
    return _syl.Syllabi(REPO, st, set(pgj["courses"])), pgj


def rehome_group(group, dept, S, pgj):
    """The sorter wanted a course that no longer exists (an old scheme's) for these files: the department's course of
    today whose syllabus teaches most of their topics (same level first), so a teacher's series stays together.
    Returns {item index: (course, old code, section)} or {}."""
    from migrate_course import units, best_unit
    own = [p for p in pgj["programmes"] if p.get("published") and is_own(p, dept)]
    lvl = lambda branch: "PG" if re.search(r"/M[A-Z]", branch) else "UG"
    nc = group[0][1]["new_course"]
    want = lvl(nc["path"])
    topic = lambda o: re.sub(r"_(\d{4}-\d{2})$", "", re.sub(r"^(Class-Notes|Notes|Lecture-Slides|Lecture-\d+|Slides)_", "",
                             os.path.splitext(os.path.basename(o["path"]))[0]))
    for scope in ([p for p in own if lvl(p["branch"]) == want], own):
        votes = {}
        for _, o in group:
            q = (nc.get("title") or "") + " " + re.sub(r"[_-]+", " ", topic(o))
            hits = [h for h in S.find(q, limit=60) if any(h["course"].startswith(p["branch"] + "/") for p in scope)][:3]
            for r, h in enumerate(hits):
                votes[h["course"]] = votes.get(h["course"], 0) + h["match"] * (1, .5, .25)[r]
        if votes:
            course, v = max(votes.items(), key=lambda x: x[1])
            if v >= 0.4 * len(group):
                us = units(S.text(course))
                return {k: (course, (nc.get("codes") or ["?"])[0], (lambda u: f"Unit-{u}" if u else "Complete-Notes")(best_unit(topic(o), us)))
                        for k, o in group}
    return {}


def pg_home(it, o, dept, S, pgj):
    """A postgraduate-labelled file the sorter put in an undergraduate course: the model picks the department's
    postgraduate course of today that teaches its topic (from the closest syllabi), or none. Returns (course, section)."""
    from migrate_course import units, best_unit
    from sorter import llm
    own = [p["branch"] + "/" for p in pgj["programmes"] if p.get("published") and is_own(p, dept)
           and re.search(r"/M[A-Z]", p["branch"])]
    if not own:
        return None
    label = os.path.splitext(it["name"])[0]
    pages = " ".join(it.get("page_texts") or [])[:1500]
    q = re.sub(r"[^A-Za-z ]+", " ", label + " " + os.path.basename(o.get("path", "")) + " " + pages[:300])
    seen, cands = set(), []
    for h in S.find(q[:200], limit=80):
        if h["course"].startswith(tuple(own)) and h["course"] not in seen:
            seen.add(h["course"]); cands.append(h["course"])
    if not cands:
        return None
    cands = cands[:8]
    lst = "\n".join(f"{k + 1}. {c.split('/')[1]} / {c.split('/')[-1]}: {S.text(c)[:450]}" for k, c in enumerate(cands))
    prompt = (f"A file from AMU's Department of {dept} is labelled for a postgraduate programme of an older scheme.\n"
              f"FILE NAME: {it['name']}\nFIRST PAGES: {pages}\n\nCANDIDATE COURSES OF TODAY (syllabus excerpts):\n{lst}\n\n"
              "Which one course teaches this file's topic (a sub-topic of a listed unit counts)? Prefer the programme the "
              "label names (MBA (FM) = MBA Finance, MHRM = MBA Human Resource, MIRM = MBA Insurance & Risk, MTTM = MBA "
              "Tourism & Travel). Answer JSON only: {\"pick\": number or 0 if none clearly teaches it, \"why\": \"short\"}")
    try:
        r = llm.client()({"max_tokens": 200, "messages": [{"role": "user", "content": prompt}]})
        j = json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
        k = int(j.get("pick") or 0)
    except Exception:  # noqa: BLE001
        return None
    if not 1 <= k <= len(cands):
        return None
    course = cands[k - 1]
    topic = re.sub(r"^(Class-Notes|Notes|Lecture-Slides|Lecture-\d+|Slides)_", "", os.path.splitext(os.path.basename(o["path"]))[0])
    u = best_unit(topic, units(S.text(course)))
    return course, (f"Unit-{u}" if u else "Complete-Notes"), (j.get("why") or "")[:150]


def guard(name, second=False):
    """Hold back the sorter's riskier placements for this collection: a postgraduate-labelled file put in an
    undergraduate course, any new course (codes must come from an official curriculum), and low-confidence picks."""
    path = os.path.join(SORT, name, "plan.json")
    plan = json.load(open(path))
    depts = [d for d in os.listdir(SCRAPE) if name.startswith(f"amu-{slug(d)}-")]
    dept = max(depts, key=len) if depts else None
    n = 0
    # placements in a course that no longer exists: carry each old course's files into today's course together
    groups, moved = {}, {}
    for k, it in enumerate(plan["items"]):
        o = it.get("outcome") or {}
        if o.get("action") == "place" and o.get("new_course") and dept:
            groups.setdefault(o["new_course"]["path"], []).append((k, o))
    if groups:
        S, pgj = _syllabi()
        for g in groups.values():
            moved.update(rehome_group(g, dept, S, pgj))
    for it in plan["items"]:      # a hold for a postgraduate label is looked at again (a postgraduate course may exist now)
        o = it.get("outcome") or {}
        if o.get("action") == "review" and o.get("was") and "placed outside this department" in (o.get("reason") or "") \
                and dept and own_folder(o["was"].get("path", ""), dept):
            it["outcome"] = o = o["was"]      # the rule that held it has since been widened
        if o.get("action") == "review" and o.get("was") and not o.get("pg_checked") and \
                "(a postgraduate course) but placed in an undergraduate" in (o.get("reason") or ""):
            it["outcome"] = o["was"]
    pgS = None
    for k, it in enumerate(plan["items"]):
        o = it.get("outcome") or {}
        if o.get("action") != "place":
            continue
        tidy(o)
        why = ""
        if dept and PG_LABEL.search(it["name"]) and any(u in o.get("path", "") for u in UG_PROGS) \
                and not FOURTH_YEAR.search(o.get("path", "")) and not only_one_year_pg(o.get("path", "")):
            pgS = pgS or _syllabi()
            home = pg_home(it, o, dept, *pgS)
            if home:
                was = "/".join(o["path"].split("/")[:4])
                o["path"] = f"{home[0]}/{home[1]}/{os.path.basename(o['path'])}"
                o["reason"] = (o.get("reason") or "") + f" [postgraduate label: moved from {was.split('/')[-1]} to the " \
                              f"department's postgraduate course that teaches it: {home[2]}]"
            else:
                o["pg_checked"] = True
        if o.get("new_course") and k in moved:
            new = moved[k]
            o.pop("new_course", None)
            o["reason"] = (o.get("reason") or "") + f" [old course {new[1]}: its subject is taught today in {new[0].split('/')[-1]}]"
            o["path"] = new[0] + "/" + new[2] + "/" + os.path.basename(o["path"])
        if o.get("new_course"):
            why = "a new course: for the AMU scrape, courses come only from official curricula"
        elif PG_LABEL.search(it["name"]) and any(u in o.get("path", "") for u in UG_PROGS) and not FOURTH_YEAR.search(o.get("path", "")) \
                and not only_one_year_pg(o.get("path", "")):
            why = f"labelled '{PG_LABEL.search(it['name']).group(0)}' (a postgraduate course) but placed in an undergraduate one"
        elif UG_LABEL.search(it["name"]) and not PG_LABEL.search(it["name"]) and any(u in o.get("path", "") for u in PG_PROGS):
            why = f"labelled '{UG_LABEL.search(it['name']).group(0)}' (an undergraduate course) but placed in a postgraduate one"
        elif dept and not own_folder(o.get("path", ""), dept) and not (second and (o.get("confidence") or 0) >= 0.75):
            why = "placed outside this department's programmes"
        elif (o.get("confidence") or 1) < 0.5:
            why = f"low confidence ({o.get('confidence')})"
        if why:
            it["outcome"] = {"action": "review", "auto": True, "reason": "held by sort_amu_scrape: " + why,
                             "suggestion": o.get("path"), "was": o, "pg_checked": o.pop("pg_checked", False)}
            n += 1
    if True:
        save_plan(plan, path)
    return n


LAB_COURSE = re.compile(r"/[A-Z]{2,6}\d*[A-Z]{0,2}\dP\d{2}[A-Z]?_|/[^/]*_(LAB|Lab|Practical)[^/]*/")


FOURTH_YEAR = re.compile(r"/[A-Z]{4,8}[78][0-9A-Z]\d{2}[A-Z]?_")   # a 4th-year (Sem7/Sem8) course: old M.Sc. year one


def only_one_year_pg(path):
    """True when the subject of this undergraduate course has only a one-year M.Sc. today, so old two-year M.A./M.Sc.
    material whose topic no M.Sc. or 4th-year course teaches may go to the B.Sc. course that teaches it."""
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    m = re.match(r"[^/]+/B(?:Sc|A)-([^/]+)/", path)
    pgs = [p for p in pgj["programmes"] if m and re.search(r"/M(?:Sc|A)-" + re.escape(m.group(1)) + "$", p["branch"])]
    return bool(pgs) and all(len(p["semesters"]) <= 2 for p in pgs)


def tidy(o):
    """Path fixes the model often misses: a converted file's old extension left in its name ('x.pptx.pdf'), and unit
    folders inside a lab course (labs use Manuals and Records)."""
    p = o.get("path") or ""
    p = re.sub(r"\.(pptx?|docx?|odp|key)(?=\.[a-z0-9]+$)", "", p, flags=re.I)
    if LAB_COURSE.search(p):
        p = re.sub(r"/(Unit-\d|Complete-Notes)/", "/Manuals/", p)
    o["path"] = p


def plans(dept):
    pre = f"amu-{slug(dept)}-"
    return sorted(n for n in os.listdir(SORT) if n.startswith(pre) and os.path.isfile(os.path.join(SORT, n, "plan.json")))


def cmd_status(a):
    for n in plans(a.dept):
        p = json.load(open(os.path.join(SORT, n, "plan.json")))
        print(f"== {n}" + ("  (applied)" if os.path.exists(os.path.join(SORT, n, "applied.json")) else ""))
        for it in p["items"]:
            if it.get("parent"):
                continue
            o = it.get("outcome") or {}
            where = (o.get("path") or o.get("target") or "").split("/", 2)[-1]
            print(f"  {it['name'][:44]:44} {o.get('action', '?'):9} {where[:80]}  {(o.get('reason') or '')[:70]}")


def verify(it, o, course, text, S, dept, pgj):
    """Second opinion on one doubtful placement: the file's first pages, the chosen course's syllabus and the other
    courses whose syllabus teaches the topic go to the model, which keeps, moves or sends it to review."""
    from sorter import llm
    pages = " ".join(it.get("page_texts") or [])[:1800]
    topic = os.path.splitext(it["name"])[0] + " " + pages[:200]
    own = tuple(p["branch"] + "/" for p in pgj["programmes"] if p.get("published") and is_own(p, dept))
    found = [r for r in S.find(re.sub(r"[^A-Za-z ]", " ", topic)[:120], limit=20) if r["course"] != course]
    alts = ([r for r in found if r["course"].startswith(own)] if own else found)[:5]       # the department's own courses
    alt_txt = "\n".join(f"- {r['course']} ({r['unit']}): {S.text(r['course'])[:500]}" for r in alts)
    prompt = (f"A file from the AMU Department of {dept} was placed in a course. Check it.\nFILE NAME: {it['name']}\n"
              f"FIRST PAGES: {pages}\n\nCHOSEN: {o['path']}\nITS SYLLABUS: {text[:1800]}\n\nOTHER COURSES THAT MAY TEACH IT:\n{alt_txt}\n\n"
              "Answer JSON only: {\"kind\": \"study\"|\"other\", \"verdict\": \"keep\"|\"move\", \"course\": \"exact course path "
              "if move\", \"unit\": \"Unit-N or null\", \"why\": \"short\"}.\n"
              "kind: study if the pages teach any topic of this subject (notes, slides, handouts, excerpts, problems) — whether or "
              "not the chosen syllabus lists it; other only for letters, notices, forms, timetables or another subject.\n"
              "verdict: syllabi are short summaries, so a sub-topic, method or worked example of a listed topic counts as taught "
              "(U-Pb dating is part of an isotope geochemistry course even if only 'radiometric dating' is listed). keep if the "
              "chosen course is a reasonable home; move only if one of the listed courses clearly fits much better.")
    try:
        r = llm.client()({"max_tokens": 400, "messages": [{"role": "user", "content": prompt}]})
        j = json.loads(re.search(r"\{.*\}", "".join(b.get("text", "") for b in r.get("content", [])), re.S).group(0))
    except Exception:  # noqa: BLE001
        return None
    v, why = j.get("verdict"), (j.get("why") or "")[:200]
    if j.get("kind") == "other":
        it["outcome"] = {"action": "review", "auto": True, "suggestion": o.get("path"), "was": o,
                         "reason": "second look: not study material of this course: " + why}
        return "review"
    lvl = level_of(pgj)
    if v == "move" and j.get("course") in {x["course"] for x in alts} and lvl(j["course"]) == lvl(course):
        rest = o["path"][len(course):]
        if j.get("unit") and re.match(r"Unit-\d$", j["unit"]):
            rest = re.sub(r"^/(Unit-\d|Complete-Notes)/", f"/{j['unit']}/", rest)
        o["path"] = j["course"] + rest
        o.setdefault("flags", []).append("second opinion: moved from " + course)
        o["reason"] = (o.get("reason") or "") + f" [moved on a second look: {why}]"
        return "moved to " + j["course"].split("/")[-1]
    o.setdefault("flags", []).append("second opinion: kept" + ("" if v == "keep" else f" (suggested {v} {j.get('course') or ''})"))
    return "kept"


def level_of(pgj):
    """UG or PG for a course path, from the degree of the programme whose folder holds it."""
    deg = {p["branch"]: p.get("degree", "") for p in pgj["programmes"]}
    def lvl(path):
        b = max((b for b in deg if path.startswith(b + "/")), key=len, default="")
        d = deg.get(b, "") or path
        return "PG" if re.match(r"(?i)m\.?\s?(sc|tech|arch|plan|a\b|com|ba)|pg", d) else "UG"
    return lvl


def cmd_check(a):
    """An independent look at every placement: does the target course's syllabus mention the file's topic? Placements
    whose topic words barely appear in the syllabus are listed for a person (they are not changed)."""
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import sej as _sej
    from sorter import syllabi as _syl
    pgj = json.load(open(os.path.join(REPO, "catalog", "programmes.json")))
    st = _sej.load_state()
    S = _syl.Syllabi(REPO, st, set(pgj["courses"]) | set(_sej.courses(st)))
    stop = set("notes lecture lectures slides unit part study material semester sem pdf ppt pptx class topic chapter "
               "introduction basic basics and the of in for to with by from msc bsc".split())
    total = weak = 0
    changed = {}
    for n in plans(a.dept):
        p = json.load(open(os.path.join(SORT, n, "plan.json")))
        for it in p["items"]:
            o = it.get("outcome") or {}
            if o.get("action") != "place":
                continue
            course = "/".join(o["path"].split("/")[:4 if "/MTech/" in o["path"] or "/BTech-and-BE/" in o["path"] else 3]) 
            course = next((c for c in S.by_course if o["path"].startswith(c + "/")), course)
            text = S.text(course).lower()
            if not text:
                continue
            label = os.path.splitext(it["name"])[0] + " " + os.path.basename(o["path"]) + " " + " ".join((it.get("page_texts") or [])[:1])[:300]
            ws = {w for w in re.findall(r"[a-z]{4,}", label.lower()) if w not in stop}
            if not ws:
                continue
            total += 1
            share = sum(1 for w in ws if w in text) / len(ws)
            if share < 0.34:
                weak += 1
                seen = any(f.startswith("second opinion") for f in o.get("flags") or [])
                # a file of a series (same label start) placed with its siblings, or one whose label names the course,
                # stays: the teacher's labels are better evidence than a summary syllabus
                pre = re.sub(r"[^a-z]+", " ", it["name"].lower())[:22]
                sibs = sum(1 for x in p["items"] if x is not it and re.sub(r"[^a-z]+", " ", x["name"].lower())[:22] == pre
                           and ((x.get("outcome") or {}).get("path") or "").startswith(course + "/"))
                tw = [w for w in re.findall(r"[a-z]{4,}", course.split("/")[-1].split("_", 1)[-1].lower()) if w not in stop]
                named = tw and sum(w in it["name"].lower() for w in tw) / len(tw) >= 0.6
                if not seen and (sibs >= 2 or named):
                    seen = True
                    o.setdefault("flags", []).append("second opinion: kept (series or named in the label)")
                    changed[n] = p
                verdict = verify(it, o, course, text, S, a.dept, pgj) if a.fix and not seen else ("seen" if seen else None)
                if verdict and verdict != "seen":
                    changed[n] = p
                print(f"  ? {n[len('amu-'):][:28]:28} {it['name'][:42]:42} -> {course.split('/')[-1][:40]} ({share:.0%})"
                      + (f"  => {verdict}" if verdict else ""))
        if n in changed:
            save_plan(changed[n], os.path.join(SORT, n, "plan.json"))
    S.save()
    print(f"{total} placements checked against their course syllabus; {weak} with little topic overlap (listed above)")


def cmd_apply(a):
    for n in plans(a.dept):
        if os.path.exists(os.path.join(SORT, n, "applied.json")):
            continue
        guard(n, second=bool(re.search(r"-again\d*$", n)))
        r = run("tools/sort_inbox.py", "apply", n, "--leave-originals")
        out = (r.stdout + r.stderr).strip().splitlines()
        print(f"{n}: {out[-1] if out else r.returncode}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("plan"); s.add_argument("dept"); s.add_argument("--teacher"); s.add_argument("--note")
    s.add_argument("--budget", type=int, default=150)
    s.add_argument("--part", help="k/n: prepare only the k-th of n slices of the teacher's files")
    s.add_argument("--resort", action="store_true", help="again, only the files an earlier round held for review or "
                   "rejected because their programme was not on the site (run after adding programmes)")
    s = sp.add_parser("rest"); s.add_argument("dept"); s.add_argument("--review", action="store_true", help="instead: the files earlier rounds left for review"); s.add_argument("--round", default="", help="with --review: 3, 4 … for a further look, once more courses exist"); s.add_argument("--budget", type=int, default=140); s.add_argument("--jobs", type=int, default=12)
    s = sp.add_parser("status"); s.add_argument("dept")
    s = sp.add_parser("apply"); s.add_argument("dept")
    s = sp.add_parser("guard"); s.add_argument("dept")
    s = sp.add_parser("check"); s.add_argument("dept"); s.add_argument("--fix", action="store_true", help="ask for a second opinion on doubtful placements")
    a = ap.parse_args()
    {"plan": cmd_plan, "rest": cmd_rest, "status": cmd_status, "apply": cmd_apply, "check": cmd_check,
     "guard": lambda a: [print(n, guard(n)) for n in plans(a.dept)]}[a.cmd](a)


if __name__ == "__main__":
    main()
