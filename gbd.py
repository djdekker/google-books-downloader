import os
import ast
import traceback
import regex as re
import requests
from time import sleep
import tempfile
from seleniumwire import webdriver
from progressbar import progressbar as bar
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.common.by import By

print("""
Google Books Downloader by @aprikyan, 2020.
 .   .   .   .   .   .   .   .   .   .   .
""")

def get_book_url():
    """
    Asks user for the URL, takes it,
    removes irrelevant suffixes, adds others,
    returns two URLs to extract data and links.
    """
    url = input("""
Step 1: Paste the URL of the book preview to be downloaded.
(e.g. https://books.google.com/books?id=buc0AAAAMAAJ&printsec=frontcover&sa=X&ved=2ahUKEwj-y8T4r5vrAhWKLewKHaIQBnYQ6AEwAXoECAQQAg#v=onepage&f=false)

Your input: """)

    if re.findall(r"id=[A-Za-z0-9_-]+", url):
        id_part = re.findall(r"id=[A-Za-z0-9_-]+", url)[-1]
    elif re.findall(r"/books/edition/[^/]+/([A-Za-z0-9_-]+)", url):
        id_part = "id=" + re.findall(r"/books/edition/[^/]+/([A-Za-z0-9_-]+)", url)[-1]
    else:
        print("Invalid input. Please try again.")
        return get_book_url()

    return (f"https://books.google.com/books?{id_part}&pg=1&hl=en#v=onepage&q&f=false",
            f"https://books.google.com/books?{id_part}&printsec=frontcover&hl=en&f=false&output=embed&source=gbs_embed")

def get_book_data(url):
    """
    Inspects the opened book, returns a
    `str` with its title and author.
    """
    driver.get(url)
    driver.refresh()
    sleep(2)
    title = driver.find_element(By.CLASS_NAME, "gb-volume-title").text
    try:
        author = driver.find_element(By.CLASS_NAME, "addmd").text
    except Exception:
        author = ""   # some books have no author listed

    name = f"{title} (b{author[1:]})" if author else title
    # the name is used as folder and file name
    return re.sub(r'[\\/:*?"<>|]', "-", name).strip()

def page_pid(url):
    """
    Page id (e.g. PP7, PA12, PT3) in a Google Books page
    image URL, or None if the URL is not a page image.
    The prefix matters: PP1, PA1 and PT1 are different pages.
    """
    if "content" not in url or "img=1" not in url:
        return None
    m = re.search(r"[?&]pg=([A-Z]+[0-9]+(?:-[A-Z]+[0-9]+)?)", url)
    return m.group(1) if m else None

def split_pid(pid):
    """
    Splits a page id into its group and number: PA12 -> ("PA", 12),
    RA1-PA213 -> ("RA1-PA", 213) (a second work bound in the same book).
    """
    m = re.match(r"(.*?)([0-9]+)$", pid)
    return m.group(1), int(m.group(2))

def count_page_requests():
    """
    Number of distinct pages requested so far.
    """
    return len({page_pid(r.url) for r in driver.requests} - {None})

def capture_requests(url, patience=6, max_rounds=400):
    """
    Scrolls through the whole book,
    returns the requests driver made.
    Stops only when `patience` rounds in a row
    brought no new page images (not as soon as
    the first page element stops changing).
    """
    driver.get(url)
    driver.refresh()
    sleep(2)

    known, stalled = 0, 0
    for _ in range(max_rounds):
        try:
            driver.find_element(By.CLASS_NAME, "pageImageDisplay").click()
        except Exception:
            pass
        # scrolling ~25 pages
        for i in range(25):
            html = driver.find_element(By.TAG_NAME, "body")
            html.click()
            html.send_keys(Keys.SPACE)
        sleep(2)

        now = count_page_requests()
        print(f"  ... {now} pages found so far", end="\r")
        stalled = stalled + 1 if now == known else 0
        known = now
        if stalled >= patience:
            break
    print()

    return str(driver.requests)

def extract_urls(requests):
    """
    Takes driver's requests as an input,
    returns a `dict` of page image URLs, keyed by page id (PP7, PA12, ...).
    Writes the content URLs it could not use
    to gbd_unmatched.txt, to spot lost pages.
    """
    urls = re.findall(r"url='(https://[^']*content[^']*)'", requests)
    pages, unmatched = {}, []

    for url in urls:
        pid = page_pid(url)
        if pid is None:
            unmatched.append(url)
            continue
        url = re.sub(r"&w=[0-9]+", "", url) + "&w=69420"
        # prefer the highest zoom level if a page was requested more than once
        if pid in pages and "zoom=3" in pages[pid] and "zoom=3" not in url:
            continue
        pages[pid] = url

    if unmatched:
        with open("gbd_unmatched.txt", "w") as f:
            f.write("\n".join(unmatched))
        print(f"\n{len(unmatched)} content URLs were not recognised as pages (see gbd_unmatched.txt).")

    return pages

def click3(book_id, pid, extract):
    """
    Asks Google's page data (the same data the viewer uses) about a page.
    `extract` is a JavaScript expression using `j` (the answer) and `p`
    (the entry of page `pid`). Returns its value, or None on any failure.
    """
    script = """
    const done = arguments[arguments.length - 1];
    const bookId = arguments[0], wanted = arguments[1];
    fetch('/books?id=' + bookId + '&pg=' + wanted + '&jscmd=click3')
      .then(r => r.json())
      .then(j => { const p = (j.page || []).find(x => x.pid === wanted);
                   const v = (%s); done(v === undefined ? null : v); })
      .catch(() => done(null));
    """ % extract
    try:
        return driver.execute_async_script(script, book_id, pid)
    except Exception:
        return None

def fetch_order(book_id, pid):
    """Position of a page in the book (0 = first page), or None."""
    return click3(book_id, pid, "p ? p.order : null")

def fetch_src(book_id, pid):
    """Image URL of a page, or None if Google does not offer it."""
    return click3(book_id, pid, "p ? p.src : null")

def fetch_listing(book_id, pid):
    """All page ids Google lists for the book."""
    return click3(book_id, pid, "(j.page || []).map(x => x.pid)") or []

def order_pages(pid_urls):
    """
    Adds pages the scrolling missed, puts the pages in reading order and
    numbers the files by their position in the book, so the title page and
    front matter come first and a missing page shows up as a gap.
    Returns {1: url, 2: url, ...}.
    """
    if not pid_urls:
        return {}
    book_id = re.search(r"[?&]id=([A-Za-z0-9_-]+)", next(iter(pid_urls.values()))).group(1)
    prefixes = {split_pid(pid)[0] for pid in pid_urls}

    # pages the scrolling did not request: ask for each missing number inside a
    # group directly (Google's page list is incomplete, but a direct request works),
    # and look a little further than the last page found
    def have_group(prefix):
        return {split_pid(pid)[1] for pid in pid_urls if split_pid(pid)[0] == prefix}

    added = []
    for prefix in sorted({split_pid(pid)[0] for pid in pid_urls}):
        found = have_group(prefix)
        todo = [n for n in range(1, max(found) + 1) if n not in found]
        extra, n = [], max(found)
        while True:
            n += 1
            pid = f"{prefix}{n}"
            src = fetch_src(book_id, pid)
            if not (src and page_pid(src) == pid) or len(extra) >= 50:
                break
            pid_urls[pid] = re.sub(r"&w=[0-9]+", "", src) + "&w=69420"
            added.append(pid)
            extra.append(pid)
            sleep(0.3)
        for n in todo:
            pid = f"{prefix}{n}"
            src = fetch_src(book_id, pid)
            if src and page_pid(src) == pid:
                pid_urls[pid] = re.sub(r"&w=[0-9]+", "", src) + "&w=69420"
                added.append(pid)
            sleep(0.3)
    if added:
        print(f"\nFetched {len(added)} pages that scrolling had missed: {', '.join(added[:40])}{' ...' if len(added) > 40 else ''}")

    groups = {}
    for pid in pid_urls:
        prefix, number = split_pid(pid)
        groups.setdefault(prefix, []).append((number, pid))

    # within one group (PP, PA, PT) the pages are consecutive, so one lookup per group is enough
    offsets = {}
    for prefix, items in groups.items():
        number, pid = min(items)
        order = fetch_order(book_id, pid)
        if order is None:
            offsets = None
            break
        offsets[prefix] = order - number

    rank = {"PR": 0, "PP": 1, "PA": 2, "PT": 3}
    def sort_key(pid):
        prefix, number = split_pid(pid)
        if offsets:
            return offsets[prefix] + number
        # fallback: parts of the book in the order PR, PP, PA, PT (a second work, RA1-..., comes after the first)
        return ("-" in prefix, rank.get(re.search(r"[A-Z]+$", prefix).group(), 4), number)

    ordered = sorted(pid_urls, key=sort_key)
    if offsets:
        position = {pid: sort_key(pid) + 1 for pid in ordered}
    else:
        print("\nNOTE: could not ask Google for the page order; using PR, PP, PA, PT instead. Check the first and last pages.")
        position = {pid: i + 1 for i, pid in enumerate(ordered)}

    for prefix, items in sorted(groups.items(), key=lambda g: position[min(g[1])[1]]):
        first, last = min(items)[1], max(items)[1]
        print(f"  {prefix}: {first}..{last} ({len(items)} pages) -> files {position[first]:03d}..{position[last]:03d}")

    return {position[pid]: pid_urls[pid] for pid in ordered}

def report_pages(pages):
    """
    Prints the first and last page number found and
    any gaps, so a missing title page is noticed at once.
    """
    if not pages:
        print("\nWARNING: no page images were found at all.")
        return
    first, last = min(pages), max(pages)
    gaps = [n for n in range(first, last + 1) if n not in pages]
    print(f"\nFound {len(pages)} pages, numbered {first} to {last}.")
    if first > 1:
        print(f"WARNING: the book starts at {first}, not 1. Pages before it (cover, title page) were not captured.")
    if gaps:
        print(f"Missing numbers in between ({len(gaps)}): {gaps[:30]}{' ...' if len(gaps) > 30 else ''}")
        print("(Often pages that are not available in the preview.)")

def save_backup():
    """
    Asks user whether to backup the available
    image URLs for later use. Does so, if yes.
    """
    save = input("""
Would you like to save a backup file (type Yes or No)?
Your input: """).upper()

    if save == "YES" or save == "Y":
        with open(f"Backup of {book_data}.txt", "w") as f:
            f.write(str(all_pages))
        print(f"Succesfully backed up the book in \"Backup of {book_data}.txt\"!")

    elif save != "NO":
        print("Invalid input. Please try again.")
        save_backup()

def select_pages(user_input, all_pages):
    """
    Takes the range of pages user specified
    and image URLs of all pages available,
    returns a `dict` with selected pages only.
    """
    ranges = user_input.replace(" ", "").split(",")
    page_numbers = []

    if "all" in ranges:
        return all_pages
    while "odd" in ranges:
        page_numbers.extend([i for i in all_pages.items() if i[0] % 2])
        ranges.remove("odd")
    while "even" in ranges:
        page_numbers.extend([i for i in all_pages.items() if i[0] % 2 == 0])
        ranges.remove("even")
    for segment in ranges:
        if "-" in segment:
            a, b = segment.split("-")
            page_numbers.extend([i for i in all_pages.items() if int(a) <= i[0] <= int(b)])
        elif int(segment) in all_pages.keys():
            page_numbers.append((int(segment), all_pages[int(segment)]))

    return dict(set(page_numbers))

def get_cookie(url):
    """
    Driver needs to behave like a real
    user to GET page images. This function
    returns a cookie to bribe Google with.
    """
    cookies = []
    driver.get(url)
    driver.refresh()

    for request in driver.requests:
        if request.headers:
            if "Cookie" in request.headers.keys():
                cookies.append(request.headers["Cookie"])
    if len(cookies) == 0:
       cookies =  driver.get_cookies()

    return cookies[0]

def download_imgs(pages, cookie, directory):
    """
    Takes the `dict` of pages to download,
    the cookie to use and the directory
    to save to, and then does the magic.
    """

    headers = {'User-Agent': "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_12_4) AppleWebKit/603.1.30 (KHTML, like Gecko) Version/10.1 Safari/603.1.30",
            "cookie": f"NID={cookie['value']}", }

    width = max(3, len(str(max(pages)))) if pages else 3

    for number, url in bar(sorted(pages.items())):
        response = requests.get(url, headers=headers, stream=True)
        response.raise_for_status()  # Check for HTTP request errors

        with open(os.path.join(directory, f"page{number:0{width}d}.png"), 'wb') as file:
            for chunk in response.iter_content(chunk_size=8192):
                file.write(chunk)

def step1():
    global book_data, all_pages

    from_url = input("""
Would you like to download a book from URL? Type No if you have a backup, otherwise type Yes.

Your input: """).upper()

    if from_url == "YES" or from_url == "Y":
        data_url, pages_url = get_book_url()
        book_data = get_book_data(data_url)
        print(f"\nWe will now process the pages of \"{book_data}\" one by one. Sit back and relax, as this may take some time, depending on the number of its pages.\n")
        reqs = capture_requests(pages_url)
        all_pages = order_pages(extract_urls(reqs))
        report_pages(all_pages)
        print("""Now that most of the job is done (yahoo!), it is highly recommended to backup the current progress we have made, so as not to lose it if an error happens to be thrown afterward.
Also, if you would like to download another segment of this book later, the backup will be used then to save your precious time.""")
        save_backup()

    elif from_url == "NO":
        backup = input("""
Enter the location of the backup file.
(e.g. C:/Users/User/Downloads/Backup_of_booktitle.txt)

Your input: """)

        try:
            book_data = os.path.basename(backup)[10:-4]
            all_pages = ast.literal_eval(open(backup, encoding="utf-8").read())
            report_pages(all_pages)
        except:
            print("Invalid input. Please try again.")
            step1()

    else:
        print("Invalid input. Please try again.")
        step1()

def step2():
    global selected_pages, cookie

    selection = input("""
Step 2: Specify the pages to be downloaded. You may use the combinations of:
-   **all**: download all pages available
-   exact numbers (e.g. 5, 3, 16)
-   ranges (e.g. 11-13, 1-100)
-   keywords odd and/or even, to download odd or even pages respectively
-   commas to seperate the tokens
Your input may look like "1, 10-50, odd, 603".
Note that only pages available for preview will be downloaded.

Your input: """)

    try:
        selected_pages = select_pages(selection, all_pages)

    except:
        print("Invalid input. Please try again.")
        step2()

    # it's a surprise tool that will help us later
    cookie = get_cookie(list(all_pages.items())[0][1])

def step3():
    main_directory = input("""
Step 3 (optional): Specify the location to download the book pages to (a new folder will be created in that directory).
ENTER to save them right here.

Your input: """)

    if main_directory == "":
        main_directory = tempfile.mkdtemp()

    try:
        new_directory = os.path.join(main_directory, book_data)
        if not os.path.exists(new_directory):
            os.mkdir(new_directory)
    except:
        try:
            new_directory = main_directory
            if not os.path.exists(new_directory):
                os.mkdir(new_directory)
        except:
            print(f"Invalid input\"{main_directory}\". Please try again, or leave the input blank to use a folder in temp.")
            step3()

    print(f"\nWe will now download all {len(selected_pages)} pages you selected. This will take a minute or two.\n")
    print(f"\nDownload folder is: {new_directory}\n")
    download_imgs(selected_pages, cookie, new_directory)

if __name__ == "__main__":
    global driver

    chrome_options = Options()
    chrome_options.add_argument("--headless")
    chrome_options.add_argument("--log-level=-1")
    chrome_options.add_experimental_option("excludeSwitches", ["enable-logging"])
    chrome_options.add_experimental_option("prefs", {"safebrowsing.enabled": True})
    driver = webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=chrome_options)

    try:
        step1()
        step2()
        step3()

    except Exception as e:
        with open("google-books-downloader_crash.log", "w") as log:
            log.write(traceback.format_exc())
        print(f"""
Something went wrong :/

Please make sure that:
-   you are connected to the Internet
-   the book you are trying to download has preview
-   you entered a valid URL of a Google Books book
-   your inputs correspond the formatting
-   you have permission to save/create files in this and the download directories

If it still repeats and you think this is an error, please report it on github.com/aprikyan/google-books-downloader.
When reporting, do not forget to attach the following file to the issue:
    {os.path.join(os.getcwd(), "google-books-downloader_crash.log")}
""")

    else:
        print(f"""
The selected pages were successfully downloaded into the "{book_data}" folder!

Note that for your convenience the pages are saved as images. If you would like to combine them in a PDF (or another format), it might be done using specialized websites and apps.""")

        # combining in PDF involves asking about its DPI, size, etc, and
        # it would take much time and RAM, so it's better to leave it to user
