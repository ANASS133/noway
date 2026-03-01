# Simple test script 
from scraper.job_scraper import ArbeitsagenturScraper 
 
def test(): 
    scraper = ArbeitsagenturScraper() 
    print("Testing scraper...") 
    jobs = scraper.search_jobs("Softwareentwickler", "Berlin", page=1) 
    print(f"Found {len(jobs)} jobs") 
    for job in jobs[:3]: 
        print(f"\nTitle: {job.get('title')}") 
        print(f"Company: {job.get('company')}") 
        print(f"Location: {job.get('location')}") 
 
if __name__ == "__main__": 
    test() 
