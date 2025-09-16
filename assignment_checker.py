#!/usr/bin/env python3
"""
Assignment Checker System using Gemini API
Evaluates student GitHub repository submissions against assignment criteria.
"""

import os
import re
import json
import time
from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass
from urllib.parse import urlparse

import google.generativeai as genai
from dotenv import load_dotenv
from github import Github, GithubException
from colorama import init, Fore, Style
import requests

# Initialize colorama for colored output
init(autoreset=True)

@dataclass
class StudentSubmission:
    """Data class to store student submission information."""
    student_name: str
    repo_url: str
    repo_content: str
    score: int
    feedback: str
    error: Optional[str] = None

class GitHubContentFetcher:
    """Handles fetching content from GitHub repositories."""
    
    def __init__(self, github_token: Optional[str] = None):
        """Initialize GitHub client with optional token for higher rate limits."""
        self.github = Github(github_token) if github_token else Github()
    
    def extract_repo_info(self, repo_url: str) -> Tuple[str, str]:
        """Extract owner and repository name from GitHub URL."""
        # Handle various GitHub URL formats
        patterns = [
            r'github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$',
            r'github\.com/([^/]+)/([^/]+)/tree/',
            r'github\.com/([^/]+)/([^/]+)/blob/',
        ]
        
        for pattern in patterns:
            match = re.search(pattern, repo_url)
            if match:
                return match.group(1), match.group(2)
        
        raise ValueError(f"Invalid GitHub URL format: {repo_url}")
    
    def fetch_repository_content(self, repo_url: str, max_files: int = 50) -> str:
        """Fetch and concatenate content from a GitHub repository."""
        try:
            owner, repo_name = self.extract_repo_info(repo_url)
            repo = self.github.get_repo(f"{owner}/{repo_name}")
            
            content_parts = [f"Repository: {repo.full_name}"]
            content_parts.append(f"Description: {repo.description or 'No description'}")
            content_parts.append(f"README:\n{self._get_readme_content(repo)}")
            content_parts.append("\n" + "="*50 + " FILES " + "="*50)
            
            # Get repository contents
            contents = repo.get_contents("")
            file_count = 0
            
            def process_contents(contents_list, path_prefix=""):
                nonlocal file_count
                for content_file in contents_list:
                    if file_count >= max_files:
                        break
                        
                    if content_file.type == "dir":
                        try:
                            dir_contents = repo.get_contents(content_file.path)
                            process_contents(dir_contents, content_file.path + "/")
                        except GithubException:
                            continue
                    else:
                        # Skip binary files and very large files
                        if (content_file.size > 100000 or 
                            self._is_binary_file(content_file.name)):
                            continue
                        
                        try:
                            file_content = content_file.decoded_content.decode('utf-8')
                            content_parts.append(f"\n--- {content_file.path} ---")
                            content_parts.append(file_content)
                            file_count += 1
                        except (UnicodeDecodeError, GithubException):
                            continue
            
            process_contents(contents)
            return "\n".join(content_parts)
            
        except Exception as e:
            raise Exception(f"Error fetching repository {repo_url}: {str(e)}")
    
    def _get_readme_content(self, repo) -> str:
        """Get README content from repository."""
        try:
            readme_files = ['README.md', 'README.txt', 'README.rst', 'README']
            for readme_name in readme_files:
                try:
                    readme = repo.get_contents(readme_name)
                    return readme.decoded_content.decode('utf-8')
                except GithubException:
                    continue
            return "No README found"
        except Exception:
            return "Could not fetch README"
    
    def _is_binary_file(self, filename: str) -> bool:
        """Check if file is likely binary based on extension."""
        binary_extensions = {
            '.exe', '.dll', '.so', '.dylib', '.bin', '.dat',
            '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.ico',
            '.mp3', '.mp4', '.avi', '.mov', '.wav',
            '.zip', '.tar', '.gz', '.rar', '.7z',
            '.pdf', '.doc', '.docx', '.xls', '.xlsx'
        }
        return any(filename.lower().endswith(ext) for ext in binary_extensions)

class AssignmentChecker:
    """Main class for checking assignments using Gemini API."""
    
    def __init__(self):
        """Initialize the assignment checker with Gemini API."""
        load_dotenv()
        
        # Configure Gemini API
        api_key = os.getenv('GEMINI_API_KEY')
        if not api_key:
            raise ValueError("GEMINI_API_KEY not found in environment variables. Please check your .env file.")
        
        genai.configure(api_key=api_key)
        self.model = genai.GenerativeModel('gemini-1.5-flash')
        
        # Initialize GitHub fetcher
        github_token = os.getenv('GITHUB_TOKEN')  # Optional for higher rate limits
        self.github_fetcher = GitHubContentFetcher(github_token)
        
        print(f"{Fore.GREEN}✓ Assignment Checker initialized successfully!")
    
    def create_marking_prompt(self, assignment_description: str, repo_content: str) -> str:
        """Create a detailed prompt for Gemini to evaluate the assignment."""
        return f"""
You are an experienced programming instructor evaluating a student's assignment submission.

ASSIGNMENT DESCRIPTION:
{assignment_description}

STUDENT SUBMISSION (GitHub Repository Content):
{repo_content}

Please evaluate this submission and provide:

1. **Score: X/10** (where X is the score out of 10)
2. **Detailed Feedback** covering:
   - Code quality and structure
   - Completeness of requirements
   - Documentation and comments
   - Best practices followed
   - Areas for improvement
   - Positive aspects of the work

EVALUATION CRITERIA:
- Functionality (30%): Does the code work and meet requirements?
- Code Quality (25%): Is the code clean, readable, and well-structured?
- Documentation (20%): Are there adequate comments and documentation?
- Best Practices (15%): Are coding standards and best practices followed?
- Creativity/Innovation (10%): Any creative solutions or extra features?

Please be constructive in your feedback and provide specific examples from the code.
Format your response clearly with the score at the top.
"""
    
    def evaluate_submission(self, repo_url: str, assignment_description: str) -> StudentSubmission:
        """Evaluate a single student submission."""
        try:
            print(f"{Fore.CYAN}Fetching repository content from: {repo_url}")
            
            # Extract student name from repo URL
            owner, repo_name = self.github_fetcher.extract_repo_info(repo_url)
            student_name = f"{owner}/{repo_name}"
            
            # Fetch repository content
            repo_content = self.github_fetcher.fetch_repository_content(repo_url)
            
            print(f"{Fore.CYAN}Evaluating submission with Gemini AI...")
            
            # Create prompt and get evaluation
            prompt = self.create_marking_prompt(assignment_description, repo_content)
            
            # Generate evaluation with retry logic
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    response = self.model.generate_content(prompt)
                    evaluation = response.text
                    break
                except Exception as e:
                    if attempt == max_retries - 1:
                        raise e
                    print(f"{Fore.YELLOW}Retry {attempt + 1}/{max_retries} due to API error...")
                    time.sleep(2)
            
            # Extract score from evaluation
            score = self._extract_score(evaluation)
            
            return StudentSubmission(
                student_name=student_name,
                repo_url=repo_url,
                repo_content=repo_content[:1000] + "..." if len(repo_content) > 1000 else repo_content,
                score=score,
                feedback=evaluation
            )
            
        except Exception as e:
            error_msg = str(e)
            print(f"{Fore.RED}Error evaluating {repo_url}: {error_msg}")
            
            return StudentSubmission(
                student_name=repo_url.split('/')[-1] if '/' in repo_url else repo_url,
                repo_url=repo_url,
                repo_content="",
                score=0,
                feedback="",
                error=error_msg
            )
    
    def _extract_score(self, evaluation: str) -> int:
        """Extract numerical score from evaluation text."""
        # Look for patterns like "Score: 8/10", "8/10", "Score: 8"
        patterns = [
            r'Score:\s*(\d+)/10',
            r'Score:\s*(\d+)\s*/\s*10',
            r'(\d+)/10',
            r'Score:\s*(\d+)',
        ]
        
        for pattern in patterns:
            match = re.search(pattern, evaluation, re.IGNORECASE)
            if match:
                score = int(match.group(1))
                return min(max(score, 0), 10)  # Ensure score is between 0 and 10
        
        # If no score found, return 5 as default
        print(f"{Fore.YELLOW}Warning: Could not extract score from evaluation, defaulting to 5")
        return 5
    
    def evaluate_multiple_submissions(self, repo_urls: List[str], assignment_description: str) -> List[StudentSubmission]:
        """Evaluate multiple student submissions."""
        results = []
        total = len(repo_urls)
        
        print(f"{Fore.GREEN}Starting evaluation of {total} submissions...")
        print(f"{Fore.BLUE}Assignment: {assignment_description[:100]}...")
        print("=" * 70)
        
        for i, repo_url in enumerate(repo_urls, 1):
            print(f"\n{Fore.MAGENTA}[{i}/{total}] Processing: {repo_url}")
            
            result = self.evaluate_submission(repo_url, assignment_description)
            results.append(result)
            
            if result.error:
                print(f"{Fore.RED}✗ Failed: {result.error}")
            else:
                print(f"{Fore.GREEN}✓ Completed - Score: {result.score}/10")
            
            # Add delay to respect API rate limits
            if i < total:
                time.sleep(1)
        
        return results
    
    def generate_summary_report(self, results: List[StudentSubmission]) -> str:
        """Generate a summary report of all evaluations."""
        successful_results = [r for r in results if not r.error]
        failed_results = [r for r in results if r.error]
        
        if not successful_results:
            return "No successful evaluations to summarize."
        
        scores = [r.score for r in successful_results]
        avg_score = sum(scores) / len(scores)
        
        report = f"""
ASSIGNMENT EVALUATION SUMMARY
=============================

Total Submissions: {len(results)}
Successful Evaluations: {len(successful_results)}
Failed Evaluations: {len(failed_results)}

SCORE STATISTICS:
- Average Score: {avg_score:.1f}/10
- Highest Score: {max(scores)}/10
- Lowest Score: {min(scores)}/10

SCORE DISTRIBUTION:
"""
        
        # Score distribution
        for score in range(10, -1, -1):
            count = scores.count(score)
            if count > 0:
                bar = "█" * count
                report += f"  {score:2d}/10: {bar} ({count})\n"
        
        if failed_results:
            report += f"\nFAILED SUBMISSIONS:\n"
            for result in failed_results:
                report += f"  - {result.student_name}: {result.error}\n"
        
        return report
    
    def save_results(self, results: List[StudentSubmission], filename: str = "evaluation_results.json"):
        """Save evaluation results to a JSON file."""
        data = {
            'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
            'summary': {
                'total_submissions': len(results),
                'successful_evaluations': len([r for r in results if not r.error]),
                'average_score': sum(r.score for r in results if not r.error) / max(1, len([r for r in results if not r.error]))
            },
            'results': [
                {
                    'student_name': r.student_name,
                    'repo_url': r.repo_url,
                    'score': r.score,
                    'feedback': r.feedback,
                    'error': r.error
                }
                for r in results
            ]
        }
        
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        
        print(f"{Fore.GREEN}✓ Results saved to {filename}")

def interactive_checker():
    """Interactive assignment checker that processes repos one by one."""
    try:
        checker = AssignmentChecker()
        
        print(f"\n{Fore.CYAN}{'='*70}")
        print(f"{Fore.CYAN}ASSIGNMENT CHECKER - Powered by Gemini AI")
        print(f"{Fore.CYAN}{'='*70}")
        
        # Get assignment description
        print(f"\n{Fore.YELLOW}Please provide the project/assignment description:")
        print(f"{Fore.YELLOW}(This will be used to create marking criteria)")
        assignment_description = input(f"{Fore.WHITE}Project Description: ").strip()
        
        if not assignment_description:
            print(f"{Fore.RED}Project description cannot be empty!")
            return
        
        print(f"\n{Fore.GREEN}✓ Project description saved!")
        print(f"\n{Fore.CYAN}Now enter GitHub repository URLs one by one.")
        print(f"{Fore.CYAN}Each repo will be evaluated immediately.")
        print(f"{Fore.YELLOW}Type 'done' or press Enter on empty line to finish.\n")
        
        results = []
        repo_count = 0
        
        while True:
            # Get repository URL
            url = input(f"{Fore.WHITE}GitHub Repo URL: ").strip()
            
            if not url or url.lower() == 'done':
                break
                
            if 'github.com' not in url:
                print(f"{Fore.RED}✗ Invalid GitHub URL: {url}")
                continue
            
            repo_count += 1
            print(f"\n{Fore.MAGENTA}[Repository {repo_count}] Processing: {url}")
            print(f"{Fore.CYAN}{'='*50}")
            
            # Evaluate this repository immediately
            result = checker.evaluate_submission(url, assignment_description)
            results.append(result)
            
            # Display immediate feedback
            if result.error:
                print(f"{Fore.RED}❌ FAILED: {result.error}")
            else:
                print(f"\n{Fore.GREEN}📊 SCORE: {result.score}/10")
                print(f"{Fore.CYAN}👤 Student: {result.student_name}")
                print(f"\n{Fore.WHITE}📝 FEEDBACK:")
                print(f"{Fore.WHITE}{'-'*40}")
                print(f"{Fore.WHITE}{result.feedback}")
            
            print(f"\n{Fore.BLUE}{'='*50}")
            print(f"{Fore.GREEN}✓ Repository {repo_count} evaluation complete!\n")
            
            # Small delay between evaluations
            time.sleep(1)
        
        # Final summary if we processed any repos
        if results:
            print(f"\n{Fore.GREEN}{'='*70}")
            print(f"{Fore.GREEN}ALL EVALUATIONS COMPLETE!")
            print(f"{Fore.GREEN}{'='*70}")
            
            # Show summary
            successful_results = [r for r in results if not r.error]
            if successful_results:
                scores = [r.score for r in successful_results]
                avg_score = sum(scores) / len(scores)
                
                print(f"\n{Fore.CYAN}📈 SUMMARY STATISTICS:")
                print(f"{Fore.WHITE}Total Repositories: {len(results)}")
                print(f"{Fore.WHITE}Successfully Evaluated: {len(successful_results)}")
                print(f"{Fore.WHITE}Average Score: {avg_score:.1f}/10")
                print(f"{Fore.WHITE}Highest Score: {max(scores)}/10")
                print(f"{Fore.WHITE}Lowest Score: {min(scores)}/10")
            
            # Save results
            checker.save_results(results)
            print(f"\n{Fore.GREEN}✓ All results saved to evaluation_results.json")
        else:
            print(f"\n{Fore.YELLOW}No repositories were processed.")
        
    except KeyboardInterrupt:
        print(f"\n{Fore.YELLOW}Evaluation interrupted by user.")
    except Exception as e:
        print(f"\n{Fore.RED}Error: {str(e)}")

def main():
    """Main function to run the assignment checker."""
    interactive_checker()

if __name__ == "__main__":
    main()
